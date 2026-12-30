"""Встроенный помощник awg2: разбор и атомарная правка конфигов, JSON Xray,
расчёты подсетей, разбор pcap. Вызывается как `py <команда> [аргументы]`.

Коды выхода: 0 — успех, 1 — ошибка (текст в stderr), 2 — не найдено,
3 — дубликат. Всё, что пишется в файлы, пишется через временный файл рядом
с целевым и os.replace: обрыв на середине не оставляет битый конфиг.
"""
import base64
import difflib
import hashlib
import importlib
import io
import json
import os
import re
import struct
import sys
import time
import unicodedata
import urllib.parse


class _Lazy:
    """Модуль, который загружается при первом обращении: большинство команд
    его не трогает, а awg2 api зовёт помощник дважды на каждый вызов."""

    def __init__(self, name):
        self._name, self._mod = name, None

    def __getattr__(self, attr):
        if self._mod is None:
            self._mod = importlib.import_module(self._name)
        return getattr(self._mod, attr)


ipaddress = _Lazy("ipaddress")
random = _Lazy("random")
secrets = _Lazy("secrets")
shutil = _Lazy("shutil")
string = _Lazy("string")
tempfile = _Lazy("tempfile")


def die(msg, code=1):
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(code)


def read(path):
    # surrogateescape: один не-UTF-8 байт в правленном руками конфиге иначе
    # останавливал все команды (peers, expire-check…), а байты так проходят
    # через чтение и запись без изменений.
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        return f.read()


def write_atomic(path, text, mode=0o600):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".awg2.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ════════════════════════ awg0.conf ════════════════════════
# Блок [Peer] может нести служебные комментарии «# ключ=значение»
# (mimicry, expires, orig_ips, note — последнюю пишет бот). Имя клиента —
# первый комментарий без «=»: валидатор имён этот знак не пропускает.

# Как парсер wireguard-tools: заголовок и ключи без учёта регистра, с
# пробелами по краям и комментарием «# …» в конце строки — такой пир живой
# для awg, значит и для нас.
PEER_SPLIT = re.compile(r"(?=^[ \t]*\[[ \t]*peer[ \t]*\][ \t]*(?:#.*)?$)", re.M | re.I)


def split_peers(text):
    parts = PEER_SPLIT.split(text)
    return parts[0], parts[1:]


def peer_name(block):
    lines = block.splitlines()
    # «[Peer] # alice» — имя в заголовке, как пишут руками и другие менеджеры
    m = re.match(r"^[ \t]*\[[ \t]*peer[ \t]*\][ \t]*#[ \t]*(.+?)[ \t]*$", lines[0] if lines else "", re.I)
    if m and "=" not in m.group(1):
        return m.group(1)
    for line in lines[1:]:
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m and "=" not in m.group(1):
            return m.group(1)
    return ""


def peer_field(block, key):
    m = re.search(r"^[ \t]*%s[ \t]*=[ \t]*([^#\r\n]*?)[ \t]*(?:#.*)?$" % re.escape(key), block, re.M | re.I)
    return m.group(1) if m else ""


def peer_meta(block, key):
    m = re.search(r"^#\s*%s=(.*?)\s*$" % re.escape(key), block, re.M)
    return m.group(1) if m else ""


def find_peer(peers, name=None, pubkey=None):
    for i, b in enumerate(peers):
        if pubkey is not None and peer_field(b, "PublicKey") == pubkey:
            return i
        if name is not None and peer_name(b) == name:
            return i
    return -1


def set_meta(block, key, value):
    block = re.sub(r"^#\s*%s=.*\n?" % re.escape(key), "", block, flags=re.M)
    if not value:
        return block
    lines = block.split("\n")
    # Метка встаёт сразу после имени, а без имени — после [Peer]
    at = 1
    for i, line in enumerate(lines[1:], 1):
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m and "=" not in m.group(1):
            at = i + 1
            break
    lines.insert(at, "# %s=%s" % (key, value))
    return "\n".join(lines)


def cmd_peers(conf):
    _, peers = split_peers(read(conf))
    for b in peers:
        pub = peer_field(b, "PublicKey")
        if not pub:
            continue
        print("\t".join([peer_name(b), pub, peer_field(b, "AllowedIPs"),
                         peer_meta(b, "expires"), peer_meta(b, "orig_ips"),
                         peer_meta(b, "mimicry"), peer_meta(b, "limit"), peer_meta(b, "blocked_by"),
                         peer_meta(b, "speed"), peer_meta(b, "limit_slow"), peer_meta(b, "slowed_by")]))


def cmd_meta_get(conf, name, key):
    """Метка клиента по имени (пусто — нет метки или клиента)."""
    _, peers = split_peers(read(conf))
    i = find_peer(peers, name=name)
    if i >= 0:
        print(peer_meta(peers[i], key))


def cmd_meta_set(conf, name, key, value):
    head, peers = split_peers(read(conf))
    i = find_peer(peers, name=name)
    if i < 0:
        die("клиент %s не найден" % name, 2)
    peers[i] = set_meta(peers[i], key, value)
    write_atomic(conf, head + "".join(peers))


# ════════════════════════ Точки входа ════════════════════════
# Клиент подключается не к серверу напрямую, а через сервер-вход (каскад,
# проброс порта): в его конфиге Endpoint — адрес входа. Список — метки шапки
# awg0.conf «# AWG_ENTRY=имя|хост:порт», вход для новых клиентов —
# «# AWG_ENTRY_DEFAULT=имя», вход клиента — метка пира «# entry=имя». Всё в
# awg0.conf — в любом бэкапе вместе с клиентами. Пустое имя — напрямую.
ENTRY_KEY, ENTRY_DEF = "AWG_ENTRY", "AWG_ENTRY_DEFAULT"
ENTRY_NAME = re.compile(r"[^\W_][\w .-]{0,23}")
ENTRY_MAX = 20
ENTRY_LINE = re.compile(r"^# (?:%s|%s)=" % (ENTRY_KEY, ENTRY_DEF))
HOST_RE = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")


def entries_read(head):
    """Шапка awg0.conf → [(имя, хост:порт)], имя входа по умолчанию."""
    ents, default = [], ""
    for line in head.splitlines():
        if line.lstrip().startswith("["):
            break
        # Адрес идёт в sed (правка Endpoint у клиентов): из чужого бэкапа — только знаки адреса
        m = re.match(r"^# %s=(.+)\|([A-Za-z0-9.:\[\]-]+)\s*$" % ENTRY_KEY, line)
        if m:
            ents.append((m.group(1), m.group(2)))
            continue
        m = re.match(r"^# %s=(.*?)\s*$" % ENTRY_DEF, line)
        if m:
            default = m.group(1)
    if default not in dict(ents):
        default = ""
    return ents, default


def entries_write(head, ents, default):
    lines = [l for l in head.split("\n") if not ENTRY_LINE.match(l)]
    at = next((i for i, l in enumerate(lines) if l.lstrip().startswith("[")), len(lines))
    lines[at:at] = (["# %s=%s|%s" % (ENTRY_KEY, n, a) for n, a in ents]
                    + (["# %s=%s" % (ENTRY_DEF, default)] if default else []))
    return "\n".join(lines)


def entry_addr(v):
    """«хост:порт» точки входа: IPv4, домен или [IPv6], порт 1-65535."""
    v = v.strip().lower()
    m6 = re.fullmatch(r"\[([0-9a-f:.]+)\]:(\d{1,5})", v)
    if m6:
        try:
            ip = ipaddress.IPv6Address(m6.group(1))
        except ValueError:
            die("Неверный IPv6: %s" % _shown(m6.group(1)), 2)
        if not ip.is_global:
            die("IPv6 входа — глобальный адрес (не fe80::, не fd00::, не локальный)", 2)
        if not 1 <= int(m6.group(2)) <= 65535:
            die("Порт входа: 1-65535", 2)
        return "[%s]:%d" % (ip.compressed, int(m6.group(2)))
    if v.startswith("["):
        die("Неверный IPv6-адрес входа — нужен [адрес]:порт, например [2001:db8::1]:443", 2)
    m = re.fullmatch(r"([^\s:/]+):(\d{1,5})", v)
    if not m:
        die("Адрес входа — хост:порт, например 203.0.113.5:443, vpn.example.com:443 или [2001:db8::1]:443", 2)
    host, port = m.group(1), int(m.group(2))
    if not 1 <= port <= 65535:
        die("Порт входа: 1-65535", 2)
    if re.fullmatch(r"[\d.]+", host):
        parts = host.split(".")
        if len(parts) != 4 or any(not p or (len(p) > 1 and p[0] == "0") or int(p) > 255 for p in parts):
            die("Неверный IPv4: %s" % host, 2)
    elif not HOST_RE.fullmatch(host):
        die("Неверный адрес: %s — нужен IPv4 или домен" % _shown(host), 2)
    return "%s:%d" % (host, port)


def cmd_entry(conf, op, *args):
    """Точки входа. Команды, меняющие вход клиентов, печатают «клиент<TAB>адрес»
    (пусто — напрямую) — по ним awg2 переписывает Endpoint в их конфигах."""
    head, peers = split_peers(read(conf))
    ents, default = entries_read(head)
    addr = dict(ents)
    arg = lambda i: args[i] if len(args) > i else ""  # noqa: E731

    def want(name):
        if name not in addr:
            die("Точки входа «%s» нет" % _shown(name), 2)
        return name

    def save():
        write_atomic(conf, entries_write(head, ents, default) + "".join(peers))

    def emit(names):
        for b in peers:
            n = peer_name(b)
            if n and n in names:
                print("%s\t%s" % (n, addr.get(peer_meta(b, "entry"), "")))

    on = lambda b: peer_meta(b, "entry")  # noqa: E731
    if op == "list":
        for n, a in ents:
            print("%s\t%s\t%d\t%d" % (n, a, sum(1 for b in peers if on(b) == n), n == default))
    elif op == "get":
        print(addr.get(arg(0), ""))
    elif op == "add":
        name, a = arg(0).strip(), entry_addr(arg(1))
        if not ENTRY_NAME.fullmatch(name):
            die("Имя входа: буквы, цифры, пробел, точка, _ и -, до 24 символов", 2)
        if name.lower() in ("direct", "напрямую") or name.lower() in (n.lower() for n in addr):
            die("Имя «%s» занято" % name, 2)
        if len(ents) >= ENTRY_MAX:
            die("Точек входа уже %d — больше нельзя" % ENTRY_MAX, 2)
        ents.append((name, a))
        save()
    elif op == "set":
        name, a = want(arg(0)), entry_addr(arg(1))
        ents[:] = [(n, a if n == name else x) for n, x in ents]
        addr[name] = a
        save()
        emit({peer_name(b) for b in peers if on(b) == name})
    elif op == "del":
        name = want(arg(0))
        hit = {peer_name(b) for b in peers if on(b) == name}
        ents[:] = [(n, x) for n, x in ents if n != name]
        del addr[name]
        if default == name:
            default = ""
        peers[:] = [set_meta(b, "entry", "") if on(b) == name else b for b in peers]
        save()
        emit(hit)
    elif op == "default":
        default = want(arg(0)) if arg(0) else ""
        save()
    elif op == "assign":
        client, name = arg(0), (want(arg(1)) if arg(1) else "")
        i = find_peer(peers, name=client)
        if i < 0:
            die("Клиента %s нет" % _shown(client), 2)
        peers[i] = set_meta(peers[i], "entry", name)
        save()
        emit({client})
    elif op == "assign-many":
        # Список клиентов через запятую; незнакомые имена — в stderr, остальные назначаются
        name = want(arg(0)) if arg(0) else ""
        names = [n for n in arg(1).split(",") if n]
        known = {peer_name(b) for b in peers if peer_name(b)}
        for n in names:
            if n not in known:
                sys.stderr.write("Клиента %s нет\n" % _shown(n))
        hit = set(names) & known
        if not hit:
            die("Ни одного клиента из списка нет", 2)
        peers[:] = [set_meta(b, "entry", name) if peer_name(b) in hit else b for b in peers]
        save()
        emit(hit)
    elif op == "assign-all":
        name = want(arg(0)) if arg(0) else ""
        peers[:] = [set_meta(b, "entry", name) if peer_name(b) else b for b in peers]
        save()
        emit({peer_name(b) for b in peers if peer_name(b)})
    elif op == "of":
        # Адрес входа клиента (пусто — напрямую или вход удалён)
        i = find_peer(peers, name=arg(0))
        print(addr.get(on(peers[i]), "") if i >= 0 else "")
    elif op == "direct":
        # Клиенты без входа — им переписывается Endpoint при смене домена сервера
        for b in peers:
            if peer_name(b) and on(b) not in addr:
                print(peer_name(b))
    else:
        die("entry list|get|add|set|del|default|assign|assign-many|assign-all|of|direct", 2)


def cmd_peer_del(conf, pubkey):
    head, peers = split_peers(read(conf))
    i = find_peer(peers, pubkey=pubkey)
    if i < 0:
        die("пир не найден", 2)
    name = peer_name(peers[i])
    del peers[i]
    text = head + "".join(peers)
    write_atomic(conf, re.sub(r"\n{3,}", "\n\n", text))
    print(name)


def cmd_peer_rekey(conf, pubkey, newpub, psk):
    """Новый ключ клиенту (перевыпуск): PublicKey и PresharedKey заменяются,
    метка «перенесён из Amnezia» снимается — конфиг теперь есть у Тулзы.
    Печатает настоящий адрес клиента (у заблокированного — из orig_ips)."""
    if not (_b64key(newpub) and _b64key(psk)):
        die("ключ неверный")
    head, peers = split_peers(read(conf))
    i = find_peer(peers, pubkey=pubkey)
    if i < 0:
        die("пир не найден", 2)
    b = re.sub(r"^([ \t]*PublicKey[ \t]*=[ \t]*).*$", lambda m: m.group(1) + newpub, peers[i], count=1, flags=re.M | re.I)
    if re.search(r"^[ \t]*PresharedKey[ \t]*=", b, re.M | re.I):
        b = re.sub(r"^([ \t]*PresharedKey[ \t]*=[ \t]*).*$", lambda m: m.group(1) + psk, b, count=1, flags=re.M | re.I)
    else:
        b = re.sub(r"^([ \t]*PublicKey[ \t]*=.*)$", lambda m: m.group(1) + "\nPresharedKey = " + psk, b, count=1,
                   flags=re.M | re.I)
    peers[i] = set_meta(b, "amnezia", "")
    write_atomic(conf, head + "".join(peers))
    print(peer_meta(peers[i], "orig_ips") or peer_field(peers[i], "AllowedIPs"))


def cmd_traffic_rekey(db, old, new):
    """Счётчики трафика и лимита клиента — на его новый ключ."""
    lock = _traffic_lock(db)
    t = Traffic(db)
    for k in ("last", "total", "reset", "warned", "badmeta"):
        if old in t.d[k]:
            t.d[k][new] = t.d[k].pop(old)
    for day in t.d["days"].values():
        if isinstance(day, dict) and old in day:
            day[new] = day.pop(old)
    t.d["last"].pop(new, None)         # прежние показания ядра — у старого ключа
    t.save()
    del lock


def cmd_peer_rename(conf, pubkey, new):
    head, peers = split_peers(read(conf))
    i = find_peer(peers, pubkey=pubkey)
    if i < 0:
        die("пир не найден", 2)
    lines = peers[i].split("\n")
    # «[Peer] # alice» — имя в заголовке главнее строк ниже (peer_name)
    m = re.match(r"^([ \t]*\[[ \t]*peer[ \t]*\][ \t]*)#[ \t]*(.+?)[ \t\r]*$", lines[0], re.I)
    if m and "=" not in m.group(2):
        lines[0] = m.group(1).rstrip()
    for j, line in enumerate(lines[1:], 1):
        m = re.match(r"^#\s+(.+?)\s*$", line)
        if m and "=" not in m.group(1):
            lines[j] = "# " + new
            break
    else:
        lines.insert(1, "# " + new)
    peers[i] = "\n".join(lines)
    write_atomic(conf, head + "".join(peers))


def cmd_free_ip(conf, want=""):
    """Свободный адрес клиента в подсети сервера («10.8.1.130/32»); с want —
    он же, если годится: в подсети, не адрес сервера и не занят (у
    заблокированного занят и настоящий адрес — orig_ips). Адреса на .0 и .255
    внутри широких сетей не выдаются: часть устройств считает их служебными."""
    head, peers = split_peers(read(conf))
    srv = ipaddress.ip_interface(peer_field(head, "Address").split(",")[0].strip())
    net = srv.network
    if net.prefixlen > 30:
        # «Address = 10.8.1.1/32» (конфиг правили руками): клиенты — по /24, как раньше
        net = ipaddress.ip_network("%s/24" % srv.ip, strict=False)
    used = {str(srv.ip)}
    for b in peers:
        for a in (peer_field(b, "AllowedIPs") + "," + peer_meta(b, "orig_ips")).split(","):
            used.add(a.split("/")[0].strip())
    first, last = int(net.network_address), int(net.broadcast_address)

    def fits(n):
        return first < n < last and n & 255 not in (0, 255) and str(ipaddress.ip_address(n)) not in used

    if want:
        n = int(ipaddress.IPv4Address(want.split("/")[0]))
        n = n if fits(n) else None
    else:
        # Первый адрес сети — обычно серверный: он — в последнюю очередь
        n = next((x for x in range(first + 2, last) if fits(x)), first + 1 if fits(first + 1) else None)
    if n is None:
        die("свободного адреса нет" if not want else "адрес занят или не из подсети", 2)
    print("%s/32" % ipaddress.ip_address(n))


def cmd_peers_clear(conf):
    head, _ = split_peers(read(conf))
    write_atomic(conf, head.rstrip("\n") + "\n")


AWG_PARAM_KEYS = ("Jc", "Jmin", "Jmax", "S1", "S2", "S3", "S4", "H1", "H2", "H3", "H4",
                  "HeaderProtectionKey", "ContentPaddingAddition", "RekeyAfterTime",
                  "RekeyTimeout", "RejectAfterTime", "KeepaliveTimeout",
                  "MaxHandshakeAttempts", "RandomTrailers", "DisableCookies")
PARAM_RE = re.compile(r"^(%s)\s*=" % "|".join(AWG_PARAM_KEYS))


def cmd_params_replace(path):
    """Заменить параметры AmneziaWG в [Interface] на строки из stdin.

    Ключи, адреса, I1-I5, DNS, MTU и секции [Peer] не трогаются: меняется
    только то, что обязано совпадать у сервера и всех клиентов.
    """
    params = [l for l in sys.stdin.read().splitlines() if l.strip()]
    if not params:
        die("пустой набор параметров")
    out, in_iface, done = [], False, False
    for line in read(path).split("\n"):
        if re.match(r"^\[Interface\]", line):
            in_iface = True
            out.append(line)
            continue
        if line.startswith("["):
            if in_iface and not done:
                if out and out[-1] == "":
                    out.pop()
                    out.extend(params)
                    out.append("")
                else:
                    out.extend(params)
                done = True
            in_iface = False
        if in_iface and PARAM_RE.match(line):
            if not done:
                out.extend(params)
                done = True
            continue
        out.append(line)
    if not done:
        out.extend(params)
    write_atomic(path, "\n".join(out))


# ── Правка параметров вручную ─────────────────────────────
# Пределы — те же, что соблюдает генератор (params.sh); здесь они проверяют
# то, что ввёл человек. Совпадать у сервера и клиентов обязаны S1-S4, H1-H4,
# HeaderProtectionKey и RandomTrailers; мусорные пакеты, ContentPaddingAddition
# и таймеры — нет (README amneziawg-go: «client-side»).
U32 = 0xFFFFFFFF
HP_MIN_S, S4_MAX, JC_MAX, S_GAP = 12, 32, 128, 10
MTU_OVERHEAD, MTU_SAFETY = 60, 24
BREAKING = ("S1", "S2", "S3", "S4", "H1", "H2", "H3", "H4", "HeaderProtectionKey", "RandomTrailers")
EDIT_BASE = ("Jc", "Jmin", "Jmax", "S1", "S2", "S3", "S4", "H1", "H2", "H3", "H4")
EDIT_3X = ("ContentPaddingAddition", "RekeyAfterTime", "RekeyTimeout", "RejectAfterTime",
           "KeepaliveTimeout", "MaxHandshakeAttempts")
EDIT_31 = ("RandomTrailers", "DisableCookies")
SWITCHES = ("RandomTrailers", "DisableCookies")


def params_editable(proto):
    keys = list(EDIT_BASE)
    if proto.startswith("3"):
        keys += EDIT_3X
    if proto == "3.1":
        keys += EDIT_31
    return keys


def _prange(v):
    """«a» или «a-b» (a ≤ b ≤ 2^32-1) → (a, b); иначе None."""
    m = re.fullmatch(r"(\d{1,10})(?:-(\d{1,10}))?", v or "")
    if not m:
        return None
    a = int(m[1])
    b = int(m[2]) if m[2] else a
    return (a, b) if a <= b <= U32 else None


def _pnum(v):
    return int(v) if re.fullmatch(r"\d{1,10}", v or "") and int(v) <= U32 else None


def _params_norm(key, val):
    val = re.sub(r"\s+", "", val or "")
    if key in SWITCHES:
        low = val.lower()
        if low in ("on", "1", "yes", "true", "да", "вкл"):
            return "on"
        if low in ("off", "0", "no", "false", "нет", "выкл", ""):
            return "off"
    return val


def params_check(proto, mtu, old, edits):
    """old — {ключ: значение} из конфига, edits — [(ключ, значение)].
    → (ошибки, предупреждения, изменённые, новый словарь)."""
    errs, warns = [], []
    editable = params_editable(proto)
    by_low = {k.lower(): k for k in AWG_PARAM_KEYS}
    new = dict(old)
    for key, val in edits:
        k = by_low.get(key.strip().lower())
        if k is None:
            errs.append(f"{key}: нет такого параметра AmneziaWG")
        elif k == "HeaderProtectionKey":
            errs.append("HeaderProtectionKey меняется перегенерацией: Протокол → новые параметры")
        elif k not in editable:
            errs.append(f"{k}: параметр AWG 3.x, а сервер на {proto}")
        else:
            new[k] = _params_norm(k, val)
    for k in SWITCHES:
        if new.get(k) == "off":
            del new[k]
    changed = [k for k in AWG_PARAM_KEYS if old.get(k, "") != new.get(k, "")]
    ch = set(changed)
    is3 = proto.startswith("3")

    def num(k, lo, hi, what):
        v = _pnum(new.get(k, ""))
        if v is None or not lo <= v <= hi:
            errs.append(f"{k} = {new.get(k, '') or 'пусто'}: нужно {what}")
            return None
        return v

    jc = num("Jc", 0, JC_MAX, f"целое 0-{JC_MAX}")
    jmin = num("Jmin", 0, 1472, "целое 0-1472")
    jmax = num("Jmax", 0, 1472, "целое 0-1472 — больше не влезет в пакет 1500, а фрагменты заметны цензору")
    if jmin is not None and jmax is not None and jmin > jmax:
        errs.append(f"Jmin ({jmin}) больше Jmax ({jmax})")
    if jc is not None and "Jc" in ch and not 3 <= jc <= 12:
        warns.append(f"Jc = {jc}: рекомендуется 3-12" + (" — без мусорных пакетов" if jc == 0 else ""))

    # Рукопожатия с паддингом обязаны влезать в 1280 — минимальный MTU IPv6
    smin = HP_MIN_S if is3 else 0
    s = {}
    for k, base, hi in (("S1", 148, 1132), ("S2", 92, 1188), ("S3", 64, 1216), ("S4", 32, S4_MAX)):
        what = f"целое {smin}-{hi}" + (" (AWG 3.x требует ≥ 12)" if is3 else "") + (" — предел amneziawg-tools" if k == "S4" else "")
        s[k] = num(k, smin, hi, what)
    if None not in (s["S1"], s["S2"], s["S3"]):
        lens = {"S1": 148 + s["S1"], "S2": 92 + s["S2"], "S3": 64 + s["S3"]}
        names = {"S1": "инициации", "S2": "ответа", "S3": "cookie"}
        pairs = (("S1", "S2"), ("S1", "S3"), ("S2", "S3"))
        for a, b in pairs:
            d = abs(lens[a] - lens[b])
            if d == 0:
                errs.append(f"{a} и {b}: пакеты {names[a]} и {names[b]} выйдут одной длины ({lens[a]} Б) — "
                            "сервер не отличит их")
            elif d < S_GAP and ({a, b} & ch):
                warns.append(f"{a} и {b}: длины пакетов {names[a]} и {names[b]} почти совпадают "
                             f"({lens[a]} и {lens[b]} Б) — генератор разводит их на {S_GAP}+")

    h = {}
    for k in ("H1", "H2", "H3", "H4"):
        r = _prange(new.get(k, ""))
        if r is None:
            errs.append(f"{k} = {new.get(k, '') or 'пусто'}: нужно число или диапазон a-b (a ≤ b ≤ {U32})")
        else:
            h[k] = r
    keys = sorted(h)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if h[a][0] <= h[b][1] and h[b][0] <= h[a][1]:
                errs.append(f"{a} и {b} пересекаются — сервер не отличит типы пакетов")
    if not is3:
        for k, (lo, hi) in h.items():
            if k not in ch:
                continue
            if lo <= 4:
                warns.append(f"{k}: задевает 1-4 — стандартные типы WireGuard, прямой признак для DPI")
            if hi > 0x7FFFFFFF:
                warns.append(f"{k}: выше 2147483647 — старый клиент AmneziaVPN для Windows не примет")
            if hi - lo < 1000:
                warns.append(f"{k}: узкий диапазон — заголовок почти постоянный, это подпись для DPI")

    cpa = 0
    if is3:
        for k in EDIT_3X:
            if k not in new:
                continue
            r = _prange(new[k])
            if r is None or r[0] < (0 if k == "ContentPaddingAddition" else 1):
                errs.append(f"{k} = {new[k] or 'пусто'}: нужно число или диапазон a-b"
                            + ("" if k == "ContentPaddingAddition" else ", от 1"))
            elif k == "ContentPaddingAddition":
                cpa = r[1]
        rat, rjt = _prange(new.get("RekeyAfterTime", "")), _prange(new.get("RejectAfterTime", ""))
        if rat and rjt and rjt[0] <= rat[1]:
            errs.append("RejectAfterTime должен быть целиком больше RekeyAfterTime — иначе сессия умрёт "
                        "раньше, чем переустановится")
        rkt = _prange(new.get("RekeyTimeout", ""))
        if rkt and rkt[0] < 5 and "RekeyTimeout" in ch:
            warns.append("RekeyTimeout меньше 5 с — лишние повторы рукопожатия")
        for k in SWITCHES:
            if k in new and new[k] != "on":
                errs.append(f"{k}: только on или off")

    # Запас до пути 1500: тот же расчёт, что у генератора (_check_mtu_headroom)
    if str(mtu).isdigit() and s.get("S4") is not None and ({"S4", "ContentPaddingAddition"} & ch):
        outer = int(mtu) + MTU_OVERHEAD + s["S4"] + cpa
        if outer > 1500 - MTU_SAFETY:
            warns.append(f"MTU {mtu}: внешний пакет до {outer} Б — не остаётся запаса до 1500; "
                         "уменьши S4" + (" или ContentPaddingAddition" if is3 else ""))
    return errs, warns, changed, new


def cmd_params_check(proto, mtu, *edits):
    """stdin — параметры сервера («Ключ = значение»), аргументы — правки
    «Ключ=значение». Вывод построчно: K ключ значение (редактируемые, после
    правок), E ошибка, W предупреждение, C изменённый ключ, B изменённый ключ,
    который обязан совпадать у клиентов, P строка нового блока параметров."""
    old = {}
    for line in sys.stdin.read().splitlines():
        m = re.match(r"^(\w+)\s*=\s*(.*?)\s*$", line)
        if m and m[1] in AWG_PARAM_KEYS:
            old[m[1]] = m[2]
    pairs = []
    for e in edits:
        if "=" not in e:
            die(f"правка «{e}»: нужно Ключ=значение")
        k, v = e.split("=", 1)
        pairs.append((k, v))
    errs, warns, changed, new = params_check(proto, mtu, old, pairs)
    out = [f"K\t{k}\t{new.get(k, 'off' if k in SWITCHES else '')}" for k in params_editable(proto)]
    out += [f"E\t{x}" for x in errs] + [f"W\t{x}" for x in warns]
    out += [f"C\t{k}" for k in changed] + [f"B\t{k}" for k in changed if k in BREAKING]
    out += [f"P\t{k} = {new[k]}" for k in AWG_PARAM_KEYS if k in new]
    print("\n".join(out))


def cmd_keepalive_set(path, value):
    text = read(path)
    new = re.sub(r"^PersistentKeepalive\s*=.*$", "PersistentKeepalive = " + value, text, flags=re.M)
    if new != text:
        write_atomic(path, new)


def cmd_i_replace(path):
    """Заменить строки I1-I5 клиента на строки из stdin (пусто — убрать)."""
    lines = [l for l in sys.stdin.read().splitlines() if l.strip()]
    out, inserted = [], False
    for line in read(path).split("\n"):
        if re.match(r"^I[1-5]\s*=", line):
            continue
        if PEER_SPLIT.match(line) and not inserted:
            while out and out[-1] == "":
                out.pop()
            out.extend(lines)
            out.append("")
            inserted = True
        out.append(line)
    write_atomic(path, "\n".join(out))


# ── Срок действия клиентов ──
def _write_need_sync(conf, text, flag):
    """Записать awg0.conf, оставив отметку «в ядро ещё не применено»: ставится
    до записи, снимает её awg2 после удачного syncconf (_expire_sync)."""
    if flag:
        try:
            os.makedirs(os.path.dirname(flag), exist_ok=True)
            open(flag, "w").close()
        except OSError:
            pass
    write_atomic(conf, text)


def cmd_expire_set(conf, name, ts):
    head, peers = split_peers(read(conf))
    i = find_peer(peers, name=name)
    if i < 0:
        die("клиент %s не найден" % name, 2)
    peers[i] = set_meta(peers[i], "expires", ts)
    write_atomic(conf, head + "".join(peers))


def cmd_expire_clear(conf, name, suspend, db="", transfer=""):
    """Снять срок. Печатает, что держит клиента дальше: traffic — лимит
    исчерпан (заблокирован), slow — лимит исчерпан (замедлен), meta —
    повреждена другая метка; пусто — свободен. db и transfer — база трафика
    и снимок счётчиков: исчерпавший лимит не получает адрес даже на время
    до прохода таймера."""
    lock = _traffic_lock(db) if db else None
    head, peers = split_peers(read(conf))
    i = find_peer(peers, name=name)
    if i < 0:
        die("клиент %s не найден" % name, 2)
    b = peers[i]
    if peer_meta(b, "blocked_by") == "traffic":
        # Блокировку держит лимит трафика: снимается только срок
        peers[i] = set_meta(b, "expires", "")
        write_atomic(conf, head + "".join(peers))
        print("traffic")
        return
    if peer_meta(b, "blocked_by") == "meta":
        # Повреждённый срок уходит вместе со сроком; блокировка снимается,
        # только если других повреждённых меток нет
        b = set_meta(b, "expires", "")
        b = _meta_guard(b, suspend, peer_field(b, "AllowedIPs"), int(time.time()), name)[0]
    else:
        b = set_meta(_unblock(b, suspend), "expires", "")
    held = "meta" if peer_meta(b, "blocked_by") == "meta" else ""
    if not held and db:
        b, held = _limit_hold(b, suspend, Traffic(db), transfer)
    peers[i] = b
    write_atomic(conf, head + "".join(peers))
    del lock
    print(held)


def _limit_hold(b, suspend, t, transfer=""):
    """Только что разблокированный — сверка с лимитом: исчерпан — снова блок
    за трафик или, в режиме «замедлять», замедление. → (блок, traffic|slow|"")."""
    limit, period = parse_limit(peer_meta(b, "limit"))
    aip, pub = peer_field(b, "AllowedIPs"), peer_field(b, "PublicKey")
    if not limit or aip == suspend or not pub:
        return b, ""
    if transfer:
        t.apply(_read_transfer(transfer), "")       # только в памяти: базу ведёт таймер
    if t.used(pub, period) < limit:
        return b, ""
    if _mbit(peer_meta(b, "limit_slow")):
        return set_meta(b, "slowed_by", "traffic"), "slow"
    return _block(b, suspend, aip, "traffic"), "traffic"


def cmd_expire_check(conf, suspend, state_dir):
    """Блокирует истёкших (AllowedIPs → suspend, исходный адрес в orig_ips)
    и предупреждает за час до срока. Печатает события построчно:
    CHANGED; EXPIRED<TAB>имя<TAB>адрес; WARN1H<TAB>имя<TAB>минут;
    META<TAB>имя<TAB>адрес|-<TAB>метки (снимает такую блокировку traffic-tick)."""
    try:
        text = read(conf)
    except OSError:
        return
    now = int(time.time())
    head, peers = split_peers(text)
    events, changed = [], False
    for i, b in enumerate(peers):
        pub, aip = peer_field(b, "PublicKey"), peer_field(b, "AllowedIPs")
        if not (pub and aip):
            continue
        name = peer_name(b) or pub[:8]
        peers[i], aip, ev = _meta_guard(b, suspend, aip, now, name, release=False)
        if ev:
            b = peers[i]
            changed = True
            events.append(ev)
        exp = meta_int(peer_meta(b, "expires"))
        if peer_meta(b, "blocked_by") == "meta" or exp is None or exp is BAD:
            continue
        if now >= exp and aip != suspend:
            if not peer_meta(b, "orig_ips"):
                b = set_meta(b, "orig_ips", aip)
            b = re.sub(r"^([ \t]*AllowedIPs\s*=\s*).+$", lambda m: m.group(1) + suspend, b, count=1, flags=re.M | re.I)
            peers[i] = b
            changed = True
            events.append("EXPIRED\t%s\t%s" % (name, aip))
        elif aip != suspend and 0 < exp - now <= 3600:
            lock = os.path.join(state_dir, "warn1h_" + re.sub(r"[^A-Za-z0-9]", "_", pub))
            if not os.path.exists(lock):
                events.append("WARN1H\t%s\t%d" % (name, max(1, (exp - now) // 60)))
                try:
                    os.makedirs(state_dir, exist_ok=True)
                    with open(lock, "w") as f:
                        f.write(str(now))
                except OSError:
                    pass
    if changed:
        _write_need_sync(conf, head + "".join(peers), os.path.join(state_dir, "need_sync"))
        print("CHANGED")
    for e in events:
        print(e)


# ── Трафик клиентов и лимиты ──
# Счётчики `awg show transfer` живут, пока поднят интерфейс, поэтому таймер
# каждые 15 с складывает их прирост в базу: по дням (DAYS_KEEP дней) и за
# всё время. Ключ — публичный ключ: переименование историю не теряет.
# Лимит — метка пира «# limit=БАЙТ/month|total»; превысивший блокируется
# как истёкший (AllowedIPs → suspend), с меткой «# blocked_by=traffic» — по
# ней таймер разблокирует его в новом месяце или после смены лимита.
DAYS_KEEP = 184                        # график за полгода (26 недель) и пара дней запаса
TRAFFIC_SAVE_EVERY = 300
SIZE_UNITS = {"": 1024 ** 3, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
SIZE_MAX = 1024 ** 5


def fmt_bytes(n):
    n = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024:
            return "%d %s" % (n, unit) if unit == "Б" else "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f ТБ" % n


def parse_size(text):
    """«50G», «500M», «1.5T», «50» (гигабайты) → байты; None — не размер.
    «500B» без K/M/G/T — не гигабайты, а ошибка; больше 1 ПБ — тоже."""
    m = re.match(r"^\s*(\d{1,7}(?:[.,]\d{1,3})?)\s*([KMGT]?)(i?B)?\s*$", text or "", re.I | re.A)
    if not m or (m.group(3) and not m.group(2)):
        return None
    n = int(float(m.group(1).replace(",", ".")) * SIZE_UNITS[m.group(2).upper()])
    return n if 0 < n <= SIZE_MAX else None


def parse_limit(value):
    """Метка «БАЙТ/период» → (байт, период) или (0, "") — нет лимита или
    метка повреждена (это отличает limit_bad)."""
    m = re.fullmatch(r"([0-9]{1,16})/(month|total)", (value or "").strip())
    return (int(m.group(1)), m.group(2)) if m and int(m.group(1)) else (0, "")


def limit_bad(value):
    return bool((value or "").strip()) and not parse_limit(value)[0]


def _read_transfer(path):
    out = {}
    try:
        for line in read(path).splitlines():
            f = line.split("\t")
            if len(f) >= 3 and f[1].isdigit() and f[2].isdigit():
                out[f[0]] = (int(f[1]), int(f[2]))
    except OSError:
        pass
    return out


class Traffic:
    """База трафика: {"v", "ifindex", "saved", "last": {pub: [rx, tx]},
    "total": {pub: n}, "days": {"ГГГГ-ММ-ДД": {pub: [rx, tx]}},
    "reset": {pub: {"p": период, "b": байт}}, "warned": {pub: "период:лимит"},
    "badmeta": {pub: "метки"}} — badmeta: о чём уже предупредили."""

    def __init__(self, path):
        self.path = path
        try:
            data = json.loads(read(path))
        except (OSError, ValueError):
            data = {}
        self.fresh = not isinstance(data, dict) or "last" not in data
        if not isinstance(data, dict):
            data = {}
        self.d = {k: data.get(k) if isinstance(data.get(k), dict) else {}
                  for k in ("last", "total", "days", "reset", "warned", "badmeta")}
        self.ifindex = str(data.get("ifindex") or "")
        self.saved = int(data.get("saved") or 0)

    def apply(self, counters, ifindex=""):
        """Прирост счётчиков с прошлого раза — в сегодняшний день. Новый
        интерфейс (другой ifindex — awg0 пересоздан) или счётчик меньше
        прежнего — отсчёт с нуля. Самый первый проход только запоминает
        счётчики: накопленное до учёта к сегодняшнему дню не относится."""
        if self.fresh and not counters:
            # Счётчиков нет (интерфейс лежит) — запоминать нечего: иначе
            # следующий проход посчитал бы всё накопленное до учёта
            return
        today = time.strftime("%Y-%m-%d")
        last, total = self.d["last"], self.d["total"]
        reborn = bool(ifindex) and bool(self.ifindex) and ifindex != self.ifindex
        day = self.d["days"].setdefault(today, {})
        for pub, (rx, tx) in counters.items():
            prev = last.get(pub)
            if self.fresh:
                drx = dtx = 0
            elif reborn or not isinstance(prev, list) or len(prev) != 2 or rx < prev[0] or tx < prev[1]:
                drx, dtx = rx, tx
            else:
                drx, dtx = rx - prev[0], tx - prev[1]
            last[pub] = [rx, tx]
            if drx or dtx:
                cur = day.get(pub) or [0, 0]
                day[pub] = [cur[0] + drx, cur[1] + dtx]
                total[pub] = int(total.get(pub) or 0) + drx + dtx
        if ifindex:
            self.ifindex = ifindex
        self.fresh = False

    @staticmethod
    def period_key(period):
        return time.strftime("%Y-%m") if period == "month" else "total"

    def raw_used(self, pub, period):
        if period == "month":
            month = time.strftime("%Y-%m")
            return sum(sum(v.get(pub) or [0, 0]) for d, v in self.d["days"].items() if d.startswith(month))
        return int(self.d["total"].get(pub) or 0)

    def used(self, pub, period):
        raw = self.raw_used(pub, period)
        r = self.d["reset"].get(pub)
        if isinstance(r, dict) and r.get("p") == self.period_key(period):
            return max(0, raw - int(r.get("b") or 0))
        return raw

    def reset(self, pub, period):
        self.d["reset"][pub] = {"p": self.period_key(period), "b": self.raw_used(pub, period)}
        self.d["warned"].pop(pub, None)

    def series(self, pubs, days):
        """Последние days дней (от старых к новым): даты, rx и tx по списку ключей."""
        dates = [time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * i)) for i in range(days - 1, -1, -1)]
        rx, tx = [], []
        for d in dates:
            v = self.d["days"].get(d) or {}
            rx.append(sum((v.get(p) or [0, 0])[0] for p in pubs))
            tx.append(sum((v.get(p) or [0, 0])[1] for p in pubs))
        return dates, rx, tx

    def since(self, pubs):
        """Первый день с трафиком этих клиентов («» — его не было): за полгода
        график почти пуст, если учёт начался месяц назад, — и это надо сказать."""
        pubs = set(pubs)
        return min((d for d, v in self.d["days"].items() if not pubs.isdisjoint(v)), default="")

    def save(self, alive=None):
        """Старше DAYS_KEEP дней — прочь; у удалённых клиентов остаётся
        только история по дням (она входит в общий трафик сервера)."""
        cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * DAYS_KEEP))
        self.d["days"] = {k: v for k, v in self.d["days"].items() if k >= cutoff and v}
        if alive is not None:
            for k in ("last", "total", "reset", "warned", "badmeta"):
                self.d[k] = {p: v for p, v in self.d[k].items() if p in alive}
        self.saved = int(time.time())
        data = dict(self.d, v=1, ifindex=self.ifindex, saved=self.saved)
        if self.fresh:
            # Счётчики ещё не запомнены: следующий проход — снова первый
            del data["last"]
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        write_atomic(self.path, json.dumps(data, separators=(",", ":")))


def _block(b, suspend, aip, reason):
    if not peer_meta(b, "orig_ips"):
        b = set_meta(b, "orig_ips", aip)
    b = re.sub(r"^([ \t]*AllowedIPs\s*=\s*).+$", lambda m: m.group(1) + suspend, b, count=1, flags=re.M | re.I)
    return set_meta(b, "blocked_by", reason)


def _unblock(b, suspend):
    orig = peer_meta(b, "orig_ips")
    if orig and peer_field(b, "AllowedIPs") == suspend:
        b = re.sub(r"^([ \t]*AllowedIPs\s*=\s*).+$", lambda m: m.group(1) + orig, b, count=1, flags=re.M | re.I)
    return set_meta(set_meta(b, "orig_ips", ""), "blocked_by", "")


PERIOD_WORD = {"month": "за месяц", "total": "всего"}


def _mbit(value):
    """Метка скорости (Мбит/с) → число; не число или 0 — 0 (без ограничения).
    isascii: «²» тоже isdigit(), а int() на нём падает — и весь план скорости с ним"""
    v = value or ""
    return int(v) if v.isascii() and v.isdigit() and 0 < int(v) <= SPEED_MAX else 0


SPEED_MAX = 10000


# ── Повреждённые метки ──
# Числовые метки — только цифры ASCII: isdigit() пропускает «²» и «①», а int()
# на них падает — вместе с проходом таймера по всем клиентам. Метку портят
# руками или подменённым бэкапом (восстанавливать может и приглашённый админ).
BAD = object()
META_HARD = ("expires", "limit")       # без них неизвестно, можно ли пускать клиента


def meta_int(value):
    """«123» (пробелы по краям можно) → 123; пусто → None; иначе BAD."""
    v = (value or "").strip()
    if not v:
        return None
    return int(v) if re.fullmatch(r"[0-9]{1,15}", v) else BAD


def bad_meta(b):
    """Повреждённые метки клиента: expires, limit, limit_slow, speed."""
    out = [k for k in ("expires",) if meta_int(peer_meta(b, k)) is BAD]
    if limit_bad(peer_meta(b, "limit")):
        out.append("limit")
    # Скорость и режим лимита — по правилу _mbit: только цифры ASCII, до SPEED_MAX; иначе
    # _mbit молча дал бы «без ограничения», а предупреждения бы не было
    for k in ("limit_slow", "speed"):
        v = peer_meta(b, k)
        if v and not (v.isascii() and v.isdigit() and int(v) <= SPEED_MAX):
            out.append(k)
    return out


def _meta_guard(b, suspend, aip, now, name, release=True):
    """Срок или лимит повреждён — неизвестно, истёк ли он и исчерпан ли
    лимит, а «бессрочный без лимита» — не то, что задумано: клиент
    блокируется своей причиной «# blocked_by=meta». Её не снимают ни новый
    месяц, ни продление, ни смена режима — только исправленная метка; тогда
    состояние считается заново (истёкший остаётся заблокирован сроком).
    → (блок, AllowedIPs, событие или ""). Пустых полей в событиях нет — «-»:
    read с IFS=таб схлопнул бы их. release=False — только блокировать:
    expire-check снимать не должен — исчерпавшего лимит traffic-tick
    заблокировал бы снова, но уже после того, как awg0 его пропустил."""
    hard = [k for k in bad_meta(b) if k in META_HARD]
    by = peer_meta(b, "blocked_by")
    if hard:
        if aip != suspend:
            return _block(b, suspend, aip, "meta"), suspend, "META\t%s\t%s\t%s" % (name, aip, ", ".join(hard))
        if by != "meta":
            return set_meta(b, "blocked_by", "meta"), aip, "META\t%s\t-\t%s" % (name, ", ".join(hard))
        return b, aip, ""
    if by != "meta" or not release:
        return b, aip, ""
    exp = meta_int(peer_meta(b, "expires"))
    if exp is not None and now >= exp:
        return set_meta(b, "blocked_by", ""), aip, "UNMETA\t%s\texpire" % name
    b = _unblock(b, suspend)
    return b, peer_field(b, "AllowedIPs"), "UNMETA\t%s\t-" % name


def cmd_meta_check(conf):
    """Клиенты с повреждёнными метками: «имя<TAB>метки» — для восстановления."""
    _, peers = split_peers(read(conf))
    for b in peers:
        bad = bad_meta(b)
        if bad and peer_field(b, "PublicKey"):
            print("%s\t%s" % (peer_name(b) or peer_field(b, "PublicKey")[:8], ", ".join(bad)))


def cmd_traffic_tick(conf, suspend, db, transfer, ifindex="", force_save="0", flag=""):
    """Проход таймера: прирост трафика в базу и проверка лимитов. События:
    CHANGED; LIMIT<TAB>имя<TAB>адрес<TAB>текст; WARN90<TAB>имя<TAB>текст;
    UNLIMIT<TAB>имя<TAB>текст; SLOW<TAB>имя<TAB>Мбит/с<TAB>текст;
    UNSLOW<TAB>имя<TAB>текст. Мягкий лимит («# limit_slow=N»): исчерпавший
    не блокируется, а замедляется до N Мбит/с («# slowed_by=traffic»).
    Повреждённые метки: META и UNMETA — как в expire-check; BADMETA<TAB>имя
    <TAB>метки — скорость или режим лимита не действуют (один раз)."""
    lock = _traffic_lock(db)
    try:
        text = read(conf)
    except OSError:
        return
    t = Traffic(db)
    t.apply(_read_transfer(transfer), ifindex)
    now = int(time.time())
    head, peers = split_peers(text)
    events, changed, alive, dirty = [], False, set(), False
    for i, b in enumerate(peers):
        pub, aip = peer_field(b, "PublicKey"), peer_field(b, "AllowedIPs")
        if not (pub and aip):
            continue
        alive.add(pub)
        name = peer_name(b) or pub[:8]
        peers[i], aip, ev = _meta_guard(b, suspend, aip, now, name)
        if ev:
            b = peers[i]
            changed = True
            events.append(ev)
        # Повреждённые скорость и режим лимита не блокируют: скорость не
        # ограничивается, исчерпавший лимит блокируется — об этом одно
        # предупреждение, пока набор повреждённых меток тот же
        soft = ", ".join(k for k in bad_meta(b) if k not in META_HARD)
        if t.d["badmeta"].get(pub, "") != soft:
            dirty = True
            if soft:
                t.d["badmeta"][pub] = soft
                events.append("BADMETA\t%s\t%s" % (name, soft))
            else:
                t.d["badmeta"].pop(pub, None)
        if peer_meta(b, "blocked_by") == "meta":
            continue
        limit, period = parse_limit(peer_meta(b, "limit"))
        slow = _mbit(peer_meta(b, "limit_slow"))
        by_traffic = peer_meta(b, "blocked_by") == "traffic"
        slowed = peer_meta(b, "slowed_by") == "traffic"
        exp = meta_int(peer_meta(b, "expires"))
        expired = isinstance(exp, int) and now >= exp
        used = t.used(pub, period) if limit else 0
        word = "%s из %s %s" % (fmt_bytes(used), fmt_bytes(limit), PERIOD_WORD.get(period, "")) if limit else ""
        over = bool(limit) and used >= limit
        # Блокировку за трафик снимает и смена режима на «замедлять»
        if by_traffic and (not over or slow):
            if expired:
                # Лимит отпустил, но истёк срок: блокировку держит уже он,
                # и снимается она сроком
                peers[i] = set_meta(b, "blocked_by", "")
            else:
                peers[i] = _unblock(b, suspend)
                if not over:
                    events.append("UNLIMIT\t%s\t%s" % (name, word or "лимит снят"))
            changed = True
            b, aip = peers[i], peer_field(peers[i], "AllowedIPs")
        # Заблокированный сроком: метка замедления ведётся и дальше — после
        # продления сразу действует положенная скорость, — но сообщений о
        # скорости заблокированного нет: «снова полная скорость» было бы неправдой
        blocked = aip == suspend
        if slowed and not (over and slow):
            peers[i] = b = set_meta(b, "slowed_by", "")
            changed = True
            if not over and not blocked:
                events.append("UNSLOW\t%s\t%s" % (name, word or "лимит снят"))
        if over and slow:
            if not slowed:
                peers[i] = set_meta(b, "slowed_by", "traffic")
                changed = True
                if not blocked:
                    events.append("SLOW\t%s\t%d\t%s" % (name, slow, word))
        elif over and aip != suspend:
            peers[i] = _block(b, suspend, aip, "traffic")
            changed = True
            events.append("LIMIT\t%s\t%s\t%s" % (name, aip, word))
        elif limit and not over and used >= limit * 0.9 and aip != suspend:
            mark = "%s:%d" % (t.period_key(period), limit)
            if t.d["warned"].get(pub) != mark:
                t.d["warned"][pub] = mark
                events.append("WARN90\t%s\t%s" % (name, word))
    if changed:
        _write_need_sync(conf, head + "".join(peers), flag)
        print("CHANGED")
    day_changed = time.strftime("%Y-%m-%d", time.localtime(t.saved)) != time.strftime("%Y-%m-%d")
    if events or changed or dirty or day_changed or force_save == "1" or now - t.saved >= TRAFFIC_SAVE_EVERY:
        try:
            t.save(alive)
        except OSError as e:
            # База не записана (нет места), а конфиг — уже да: о блокировках
            # сказать надо. Предупреждения помнит сама база — без неё они
            # повторялись бы каждый проход
            sys.stderr.write("база трафика не записана: %s\n" % e)
            events = [x for x in events if not x.startswith(("WARN90\t", "BADMETA\t"))]
    del lock
    for e in events:
        print(e)


def cmd_traffic_save(db, transfer, ifindex=""):
    """Прирост счётчиков — в базу сейчас (перед остановкой awg0): без проверки
    лимитов и правки конфига."""
    counters = _read_transfer(transfer)
    if not counters:
        return
    lock = _traffic_lock(db)
    t = Traffic(db)
    t.apply(counters, ifindex)
    t.save()
    del lock


def cmd_traffic_merge(db, src):
    """Трафик клиентов из бэкапа — в базу. На сервере, где клиент уже считается,
    своё больше (счётчик только растёт) и остаётся; из бэкапа берётся то,
    чего здесь нет или меньше. Файл мог прийти чужим: только ключи WireGuard,
    дни ГГГГ-ММ-ДД и числа. Показания ядра (last) не переносятся."""
    if os.path.getsize(src) > 64 * 1024 * 1024:
        die("база трафика больше 64 МБ")
    data = json.loads(read(src))
    if not isinstance(data, dict):
        die("это не база трафика")

    def num(v):
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 1 << 60

    def part(d, k):
        v = d.get(k)
        return v if isinstance(v, dict) else {}

    lock = _traffic_lock(db)
    t = Traffic(db)
    for pub, n in part(data, "total").items():
        if not (_b64key(pub) and num(n)) or n <= int(t.d["total"].get(pub) or 0):
            continue
        t.d["total"][pub] = n
        t.d["reset"].pop(pub, None)
        r = part(data, "reset").get(pub)
        if isinstance(r, dict) and num(r.get("b")) and re.fullmatch(r"total|\d{4}-\d\d", str(r.get("p")), re.A):
            t.d["reset"][pub] = {"p": r["p"], "b": r["b"]}
        w = part(data, "warned").get(pub)
        if isinstance(w, str) and re.fullmatch(r"(?:total|\d{4}-\d\d):\d{1,16}", w, re.A):
            t.d["warned"][pub] = w
    for day, vals in part(data, "days").items():
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", day, re.A) or not isinstance(vals, dict):
            continue
        cur = t.d["days"].setdefault(day, {})
        for pub, v in vals.items():
            if _b64key(pub) and isinstance(v, list) and len(v) == 2 and num(v[0]) and num(v[1]) \
                    and sum(v) > sum(cur.get(pub) or [0, 0]):
                cur[pub] = v
    # awg0 поднимется заново — его счётчики пойдут с нуля и считаются целиком
    t.fresh = False
    t.save()
    del lock


def cmd_speed_plan(conf, suspend):
    """План скорости для tc: «адрес<TAB>Мбит/с» на каждый адрес клиента с
    ограничением — своей скоростью («# speed=N») или мягким лимитом трафика
    (замедлен — «# slowed_by=traffic», до «# limit_slow=N»); действует
    меньшее. Заблокированные (адрес-заглушка) — без строк."""
    import ipaddress
    try:
        _, peers = split_peers(read(conf))
    except OSError:
        return
    for b in peers:
        aip = peer_field(b, "AllowedIPs")
        if not aip or aip == suspend:
            continue
        rates = [r for r in (_mbit(peer_meta(b, "speed")),
                             _mbit(peer_meta(b, "limit_slow")) if peer_meta(b, "slowed_by") == "traffic" else 0) if r]
        if not rates:
            continue
        for a in aip.split(","):
            try:
                net = ipaddress.ip_network(a.strip(), strict=False)
            except ValueError:
                continue
            print("%s\t%d" % (net, min(rates)))


def _traffic_lock(db):
    """Таймер и вызовы API правят базу по очереди."""
    import fcntl
    try:
        os.makedirs(os.path.dirname(os.path.abspath(db)), exist_ok=True)
        f = open(db + ".lock", "a")
        fcntl.flock(f, fcntl.LOCK_EX)
        return f
    except OSError:
        return None


def cmd_limit_set(conf, db, name, size, period="month", transfer="", ifindex=""):
    """Лимит клиенту: размер («50G»), off — снять. Лимит «всего» считается
    с этой минуты; «за месяц» — с начала месяца. transfer — снимок
    `awg show transfer`: прирост до этой минуты в новый отсчёт не попадает."""
    if size != "off":
        n = parse_size(size)
        if n is None:
            die("размер не распознан: %s (пример: 50G, 500M)" % size)
        if period not in PERIOD_WORD:
            die("период: month или total")
    lock = _traffic_lock(db)
    head, peers = split_peers(read(conf))
    i = find_peer(peers, name=name)
    if i < 0:
        die("клиент %s не найден" % name, 2)
    if size == "off":
        peers[i] = set_meta(peers[i], "limit", "")
        write_atomic(conf, head + "".join(peers))
        return
    pub = peer_field(peers[i], "PublicKey")
    t = Traffic(db)
    if transfer:
        t.apply(_read_transfer(transfer), ifindex)
    old, old_period = parse_limit(peer_meta(peers[i], "limit"))
    if period == "total" and old_period != "total":
        t.reset(pub, "total")
    t.d["warned"].pop(pub, None)
    t.save()
    peers[i] = set_meta(peers[i], "limit", "%d/%s" % (n, period))
    write_atomic(conf, head + "".join(peers))
    del lock
    print(fmt_bytes(n))


def cmd_limit_reset(conf, db, name, transfer="", ifindex=""):
    """Обнулить счётчик лимита (до конца периода)."""
    lock = _traffic_lock(db)
    _, peers = split_peers(read(conf))
    i = find_peer(peers, name=name)
    if i < 0:
        die("клиент %s не найден" % name, 2)
    limit, period = parse_limit(peer_meta(peers[i], "limit"))
    if limit_bad(peer_meta(peers[i], "limit")):
        die("метка лимита у %s повреждена — задай лимит заново" % name)
    if not limit:
        die("у клиента %s нет лимита" % name)
    t = Traffic(db)
    if transfer:
        t.apply(_read_transfer(transfer), ifindex)
    t.reset(peer_field(peers[i], "PublicKey"), period)
    t.save()
    del lock


def cmd_traffic_daily(conf, db, transfer, name="", days="30"):
    """Трафик по дням: сервер целиком (с разбивкой по клиентам) или один
    клиент. Несохранённый прирост счётчиков учитывается, база не пишется."""
    try:
        days = max(1, min(DAYS_KEEP, int(days)))
    except ValueError:
        days = 30
    _, peers = split_peers(read(conf))
    names = {peer_field(b, "PublicKey"): peer_name(b) for b in peers if peer_field(b, "PublicKey")}
    t = Traffic(db)
    t.apply(_read_transfer(transfer))
    if name:
        pubs = [p for p, n in names.items() if n == name]
        if not pubs:
            die("клиент %s не найден" % name, 2)
    else:
        pubs = sorted({p for v in t.d["days"].values() for p in v} | set(names))
    dates, rx, tx = t.series(pubs, days)
    out = {"name": name, "days": dates, "rx": rx, "tx": tx, "total": sum(rx) + sum(tx), "since": t.since(pubs)}
    if not name:
        rows = []
        for p, n in names.items():
            _, r, s = t.series([p], days)
            if sum(r) + sum(s):
                rows.append({"name": n or p[:8], "rx": sum(r), "tx": sum(s)})
                # d — по дням (приём + отдача): мини-график в карточке клиента. За
                # полгода он не рисуется, а на сотне клиентов это сотни килобайт
                if days <= 31:
                    rows[-1]["d"] = [a + b for a, b in zip(r, s)]
        out["clients"] = sorted(rows, key=lambda c: -(c["rx"] + c["tx"]))
    print(json.dumps(out, ensure_ascii=False))


def _wgobf_names(conf):
    """wgobf0.conf: ключ клиента → имя из «# client=имя» в его [Peer]."""
    names, name = {}, None
    for line in read(conf).splitlines():
        line = line.strip()
        if line == "[Peer]":
            name = None
        elif line.startswith("# client="):
            name = line[len("# client="):]
        elif name and line.startswith("PublicKey") and "=" in line:
            names[line.split("=", 1)[1].strip()] = name
    return names


def cmd_traffic_now(conf, transfer, wconf="", wtransfer=""):
    """Счётчики awg0 сейчас — для живой скорости в панели: время (с долями
    секунды) и {имя: [приём, отдача]}; клиенты WG + обфускатора (wgobf0) —
    отдельно в wpeers, имена у них свои. Только чтение, база трафика не трогается."""
    _, peers = split_peers(read(conf))
    names = {peer_field(b, "PublicKey"): peer_name(b) for b in peers if peer_field(b, "PublicKey")}
    out = {}
    for pub, (rx, tx) in _read_transfer(transfer).items():
        if pub in names:
            out[names[pub] or pub[:8]] = [rx, tx]
    wout = {}
    if wconf and wtransfer and os.path.isfile(wconf):
        wnames = _wgobf_names(wconf)
        for pub, (rx, tx) in _read_transfer(wtransfer).items():
            if pub in wnames:
                wout[wnames[pub]] = [rx, tx]
    print(json.dumps({"ts": round(time.time(), 3), "peers": out, "wpeers": wout}, ensure_ascii=False))


def cmd_traffic_rows(conf, db, transfer):
    """Для меню: имя, лимит (байт), период, использовано по лимиту, за
    месяц, сегодня, причина блокировки — построчно через табуляцию."""
    _, peers = split_peers(read(conf))
    t = Traffic(db)
    t.apply(_read_transfer(transfer))
    today = time.strftime("%Y-%m-%d")
    for b in peers:
        pub = peer_field(b, "PublicKey")
        if not pub:
            continue
        limit, period = parse_limit(peer_meta(b, "limit"))
        by = peer_meta(b, "blocked_by") or ("expire" if peer_meta(b, "orig_ips") else "")
        print("\t".join(str(x) for x in (
            peer_name(b), limit, period, t.used(pub, period) if limit else 0, t.raw_used(pub, "month"),
            sum((t.d["days"].get(today) or {}).get(pub) or [0, 0]), by)))


def cmd_traffic_report(conf, db, transfer, days="14"):
    """Трафик сервера по дням столбиками и клиенты за 30 дней — для меню."""
    try:
        days = max(1, min(DAYS_KEEP, int(days)))
    except ValueError:
        days = 14
    _, peers = split_peers(read(conf))
    names = {peer_field(b, "PublicKey"): peer_name(b) for b in peers if peer_field(b, "PublicKey")}
    t = Traffic(db)
    t.apply(_read_transfer(transfer))
    pubs = sorted({p for v in t.d["days"].values() for p in v} | set(names))
    dates, rx, tx = t.series(pubs, days)
    top = max([a + b for a, b in zip(rx, tx)] + [1])
    print("По дням (↓ от клиентов + ↑ к клиентам):")
    for d, a, b in zip(dates, rx, tx):
        bar = "▇" * int(round(28 * (a + b) / top)) if a + b else ""
        print("  %s.%s  %-28s %s" % (d[8:], d[5:7], bar, fmt_bytes(a + b) if a + b else "—"))
    print("  Итого за %d дн.: %s" % (days, fmt_bytes(sum(rx) + sum(tx))))
    rows = []
    for p, n in names.items():
        _, r, s = t.series([p], 30)
        if sum(r) + sum(s):
            rows.append((sum(r) + sum(s), n or p[:8]))
    if rows:
        print("")
        print("Клиенты за 30 дней:")
        for total, n in sorted(rows, reverse=True)[:15]:
            print("  %-24s %s" % (n, fmt_bytes(total)))


def cmd_size_parse(text):
    n = parse_size(text)
    if n is None:
        die("размер не распознан: %s" % text)
    print(n)


# ════════════════════════ сети ════════════════════════
def cmd_net_of(cidr):
    print(ipaddress.ip_network(cidr.split(",")[0].strip(), strict=False))


def cmd_pick_net(pool="wgobf"):
    """Свободная /24, не пересекающаяся ни с одним адресом и маршрутом из stdin.
    pool=awg — 10.[10-55].x (как всегда выбирался AWG), иначе пулы
    WG+обфускатора: 10.[60-99].x, 172.16-31.x, 192.168.x."""
    taken = []
    for tok in re.findall(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?(?![\d.])", sys.stdin.read()):
        try:
            n = ipaddress.ip_network(tok, strict=False)
        except ValueError:
            continue
        if n.prefixlen:
            taken.append(n)
    pools = [lambda: "10.%d.%d.0/24" % (random.randint(60, 99), random.randint(1, 254)),
             lambda: "172.%d.%d.0/24" % (random.randint(16, 31), random.randint(1, 254)),
             lambda: "192.168.%d.0/24" % random.randint(100, 250)]
    if pool == "awg":
        pools.insert(0, lambda: "10.%d.%d.0/24" % (random.randint(10, 55), random.randint(1, 254)))
    for pick in pools:
        for _ in range(300):
            net = ipaddress.ip_network(pick())
            if not any(net.overlaps(t) for t in taken):
                print(net)
                return
    die("свободной /24 нет")


def cmd_net_overlaps(cidr):
    """0 — сеть cidr пересекается с чем-то из stdin, 1 — свободна."""
    net = ipaddress.ip_network(cidr, strict=False)
    for tok in re.findall(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?(?![\d.])", sys.stdin.read()):
        try:
            n = ipaddress.ip_network(tok, strict=False)
        except ValueError:
            continue
        if n.prefixlen and net.overlaps(n):
            print(n)
            return
    sys.exit(1)


def cmd_allowed_except(ip):
    """AllowedIPs «весь IPv4, кроме сервера»: иначе пакеты обфускатора клиента
    к серверу уйдут в сам туннель. Работает на любой платформе, в отличие от FwMark."""
    srv = ipaddress.ip_network(ip + "/32")
    nets = sorted(ipaddress.ip_network("0.0.0.0/0").address_exclude(srv))
    print(", ".join(str(n) for n in nets) + ", ::/0")


def cmd_rand_key(n="32"):
    alphabet = string.ascii_letters + string.digits
    print("".join(secrets.choice(alphabet) for _ in range(int(n))))


def cmd_phobos_link(path, name):
    conf = open(path, "rb").read()
    print("phobos://" + base64.urlsafe_b64encode(conf).decode().rstrip("=")
          + "#" + urllib.parse.quote(name))


# Чужой конфиг (вставка, бот, бэкап) awg-quick читает своим разбором на bash и
# выполняет хуки от root. Фильтр обязан видеть строки ровно так же: всё, что
# они прочли бы по-разному, — дыра. Поэтому разбор один на все пути, а конфиг
# с символами, которые Python и bash понимают по-разному, не принимается.
QUICK_HOOKS = ("preup", "postup", "predown", "postdown", "saveconfig")
QUICK_SPACE = " \t\n\v\f\r"      # [[:space:]] при LC_ALL=C, как в awg-quick


def quick_lines(path):
    """Конфиг глазами awg-quick: [(строка, ключ)]. Комментарий — с
    первого «#», ключ — до первого «=» (нет «=» — вся строка), в нижнем
    регистре; заголовок [Interface] — ключ "[interface]" (и «[ Interface ]»).

    Не конфиг — отказ: управляющие символы (NUL bash выбрасывает, и «Pre\\0Up»
    становится хуком; одиночный \\r Python счёл бы концом строки) и не-ASCII
    вне комментариев (неразрывный пробел — пробел для Python, но не для bash).
    Из строк убираются BOM в начале файла и \\r в конце строки."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    out = []
    for n, line in enumerate(raw.decode("utf-8", "surrogateescape").split("\n"), 1):
        line = line.rstrip("\r")
        m = re.search(r"[\x00-\x08\x0a-\x1f\x7f]", line)
        if m:
            die("Конфиг не принят: в строке %d управляющий символ (код %d)" % (n, ord(m.group())))
        code = line.split("#", 1)[0]
        m = re.search(r"[^\x00-\x7f]", code)
        if m:
            die("Конфиг не принят: в строке %d вне комментария — символ не из ASCII (U+%04X)"
                % (n, ord(m.group())))
        key = code.split("=", 1)[0].strip(QUICK_SPACE).lower()
        if key.startswith("[") and re.sub(r"[ \t]", "", key) == "[interface]":
            key = "[interface]"
        out.append((line, key))
    if not any(key == "[interface]" for _, key in out):
        die("Нет секции [Interface]")
    return out


def cmd_exit_conf_fix(path):
    """Конфиг клиента к exit-ноде: Table = off обязателен (иначе awg-quick
    уведёт в туннель весь сервер вместе с SSH), DNS выбрасываем (awg-quick
    перепишет resolv.conf сервера или упадёт без resolvconf). PreUp/PostUp/
    PreDown/PostDown тоже: awg-quick выполняет их через bash от root, а конфиг
    приходит снаружи (вставка, бот, чужой бэкап) — это данные, не скрипт.
    SaveConfig — чтобы awg-quick не переписывал файл при остановке. Убираются
    в любой секции: вне [Interface] им всё равно не место."""
    out = []
    for line, key in quick_lines(path):
        if key == "[interface]":
            out += ["[Interface]", "Table = off"]
        elif key not in QUICK_HOOKS + ("table", "dns"):
            out.append(line)
    write_atomic(path, "\n".join(out))


# Параметры AmneziaWG в профиле WARP: Cloudflare их не знает, но мусорные
# пакеты и первый пакет I1 перед рукопожатием проводят его мимо DPI.
WARP_AWG_KEYS = ["Jc", "Jmin", "Jmax", "S1", "S2", "S3", "S4", "H1", "H2", "H3", "H4", "I1", "I2", "I3", "I4", "I5"]
_WARP_NUM = re.compile(r"^\d{1,10}(-\d{1,10})?$")


def _ini_pairs(text):
    """(секция в нижнем регистре, ключ, значение) — строки «Ключ = значение»."""
    sec = ""
    for line in text.replace("\r", "").split("\n"):
        t = line.strip()
        if t.startswith("["):
            sec = t.lower()
            continue
        k, sep, v = t.partition("=")
        if sep:
            yield sec, k.strip(), v.strip()


def cmd_warp_merge(dst, src):
    """Узел и обфускация из конфига warpscout (-conf) — в профиль WARP: Endpoint
    в [Peer] и параметры AmneziaWG в [Interface]. Ключи и адрес профиля — свои:
    у сканера своя учётная запись. Параметры, которых в найденном нет (I2…I5),
    остаются. I1 — произвольная строка («<b 0x…>»), её не трогает ни sed, ни shell."""
    found, ep = {}, ""
    for sec, k, v in _ini_pairs(read(src)):
        if sec == "[interface]" and k in WARP_AWG_KEYS and v:
            if k[0] in "JSH" and not _WARP_NUM.match(v):
                die(f"{k} = {v}: не число")
            if "\n" in v or len(v) > 4096:
                die(f"{k}: слишком длинное значение")
            found[k] = v
        elif sec == "[peer]" and k == "Endpoint":
            ep = v
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}:\d{1,5}|\[[0-9A-Fa-f:]+\]:\d{1,5}", ep):
        die("в найденном конфиге нет Endpoint")
    out, sec, done = [], "", False

    def put_params():
        while out and not out[-1].strip():
            out.pop()
        out.extend(f"{k} = {found[k]}" for k in WARP_AWG_KEYS if k in found)
        out.append("")

    for line in read(dst).replace("\r", "").split("\n"):
        t = line.strip()
        if t.startswith("["):
            if sec == "[interface]" and not done:
                put_params()
                done = True
            sec = t.lower()
            out.append(line)
            continue
        k = t.partition("=")[0].strip()
        if sec == "[interface]" and k in found:
            continue
        if sec == "[peer]" and k == "Endpoint":
            out.append(f"Endpoint = {ep}")
            continue
        out.append(line)
    if sec == "[interface]" and not done:
        put_params()
        done = True
    if not done:
        die("в профиле нет секции [Interface]")
    write_atomic(dst, "\n".join(out).rstrip("\n") + "\n")


def cmd_ws_junk(text_file):
    """Строка «warpscout scan -proto awg -jc N -jmin N -jmax N [-i1 "…"|-i1 none]»
    из вывода find-junk → по строке «-jc» «N» … (готовые аргументы скана)."""
    import shlex
    cmd = ""
    for line in read(text_file).replace("\r", "").split("\n"):
        if re.search(r"\bscan\b.*-jc\s+\d", line):
            cmd = line.strip()
    if not cmd:
        die("find-junk не нашёл набор")
    try:
        argv = shlex.split(cmd)
    except ValueError as e:
        die(f"команда find-junk не разобрана: {e}")
    args, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("-jc", "-jmin", "-jmax") and i + 1 < len(argv) and _WARP_NUM.match(argv[i + 1]):
            args += [a, argv[i + 1]]
            i += 2
        elif a == "-i1" and i + 1 < len(argv) and "\n" not in argv[i + 1]:
            args += [a, argv[i + 1]]
            i += 2
        else:
            i += 1
    if "-jc" not in args:
        die("в команде find-junk нет -jc")
    print("\n".join(args))


# Хуки awg-quick/wg-quick (PreUp/PostUp/PreDown/PostDown) выполняются через
# eval от root. Конфиг сервера из бэкапа мог прийти чужой — пропускаем только
# команды, какие пишет сама Тулза и её прежние версии: iptables/ip6tables,
# включение ip_forward, MTU интерфейса, true; плюс точные команды из allow.
_HOOK_REDIR = r"(?:\s+(?:2>/dev/null|>/dev/null(?:\s+2>&1)?|2>&1))*"
_HOOK_TOKEN = r"""(?:[A-Za-z0-9_.:/,!=+%@-]+|"[A-Za-z0-9_.:/,!=+%@ -]*"|'[A-Za-z0-9_.:/,!=+%@ -]*')"""
HOOK_SAFE = [
    re.compile(r"^(?:iptables|ip6tables)(?:\s+%s)+%s$" % (_HOOK_TOKEN, _HOOK_REDIR)),
    re.compile(r"^echo\s+1\s*>\s*/proc/sys/net/ipv4/ip_forward$"),
    re.compile(r"^sysctl\s+(?:-q\s+)?-q?w\s+net\.ipv4\.ip_forward=1%s$" % _HOOK_REDIR),
    re.compile(r"^ip\s+link\s+set\s+(?:dev\s+)?[A-Za-z0-9_.%%-]{1,15}\s+mtu\s+\d{3,5}%s$" % _HOOK_REDIR),
    re.compile(r"^true$"),
]


def _hook_cmd_safe(cmd, allow):
    if cmd in allow:
        return True
    if not any(r.match(cmd) for r in HOOK_SAFE):
        return False
    # iptables --modprobe=ПРОГРАММА (и сокращения getopt: --mod, --modp…)
    # запускает любую программу — такой «iptables» не пропускаем
    for tok in cmd.split():
        name = tok.strip("\"'").split("=", 1)[0]
        # «-M» бывает слитно со значением и с другими ключами: -M/путь, -nM
        if (re.match(r"-(?![-j])[^-]*M", name) or (len(name) > 3 and "--modprobe".startswith(name))
                or name.startswith("--modprobe")):
            return False
    return True


def cmd_conf_hooks(path, mode, *allow):
    """Хуки конфига сервера: check — напечатать недопустимые команды
    («ключ<TAB>команда»), fix — убрать их из файла (допустимые остаются,
    SaveConfig — всегда), own — убрать все хуки и поставить свои: PostUp и
    PostDown из allow. Команды делятся по «;», «||» и «&&»: недопустима хоть
    одна ветка — убирается вся команда. Хук ищется в любой секции: в [Peer]
    ему не место, а ошибиться с границей секции — выполнить чужую команду."""
    if mode not in ("check", "fix", "own") or (mode == "own" and len(allow) != 2):
        die("режим: check | fix | own PostUp PostDown")
    out, bad = [], []
    for line, key in quick_lines(path):
        if key == "[interface]" and mode == "own":
            out.append("[Interface]")
            if allow:
                out += ["PostUp = " + allow[0], "PostDown = " + allow[1]]
                allow = ()              # второй [Interface] — без повтора
            continue
        if key not in QUICK_HOOKS:
            out.append(line)
            continue
        if mode == "own":
            continue
        # Команда — вместе с комментарием: «#» в допустимых командах нет, и
        # другие правки этой строки (аплинк в NAT) не прочтут его как команду
        name, sep, value = (p.strip(QUICK_SPACE) for p in line.partition("="))
        if key == "saveconfig" or not sep or name.lower() != key:
            bad.append((name if name.lower() == key else key, line.strip(QUICK_SPACE)))
            continue
        cmds = [c.strip(QUICK_SPACE) for c in value.split(";") if c.strip(QUICK_SPACE)]
        keep = [c for c in cmds
                if all(_hook_cmd_safe(alt.strip(QUICK_SPACE), allow) for alt in re.split(r"\|\||&&", c))]
        bad += [(name, c) for c in cmds if c not in keep]
        if keep:
            out.append(line if len(keep) == len(cmds) else "%s = %s" % (name, "; ".join(keep)))
    for key, cmd in bad:
        print("%s\t%s" % (key, cmd))
    if mode != "check":
        write_atomic(path, "\n".join(out))


# ════════════════════════ Xray ════════════════════════
SKIP_PROTO = ("freedom", "blackhole", "dns")
KNOWN_IN = {"xray0", "tun-in", "tun-probe", "socks-in"}
XRAY_IF = "xray0"                   # интерфейс входа tun — как XRAY_IF в awg2
SNIFF = {"enabled": True, "destOverride": ["http", "tls", "quic"]}


def jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def jsave(path, conf):
    write_atomic(path, json.dumps(conf, indent=2, ensure_ascii=False) + "\n", 0o600)


def proxy_tags(conf):
    return [o["tag"] for o in conf.get("outbounds", [])
            if o.get("tag") and o.get("protocol") not in SKIP_PROTO]


def apply_transport(ss, net, get):
    if net == "ws":
        cfg = {}
        if get("path"):
            cfg["path"] = get("path")
        if get("host"):
            cfg["headers"] = {"Host": get("host")}
        ss["wsSettings"] = cfg
    elif net == "grpc":
        cfg = {}
        svc = get("serviceName") or get("svc") or get("path")
        if svc:
            cfg["serviceName"] = svc
        if get("mode") == "multi":
            cfg["multiMode"] = True
        ss["grpcSettings"] = cfg
    elif net in ("xhttp", "splithttp"):
        # Без path сервер отдаёт 404 на корень: TLS проходит, трафика нет
        cfg = {k: get(k) for k in ("path", "host", "mode") if get(k)}
        if get("extra"):
            try:
                cfg["extra"] = json.loads(get("extra"))
            except ValueError:
                pass
        ss["xhttpSettings" if net == "xhttp" else "splithttpSettings"] = cfg
    elif net == "httpupgrade":
        ss["httpupgradeSettings"] = {k: get(k) for k in ("path", "host") if get(k)}
    elif net in ("h2", "http"):
        # Транспорт HTTP/2 из Xray убран в пользу XHTTP stream-one
        cfg = {"mode": "stream-one"}
        if get("path"):
            cfg["path"] = get("path")
        if get("host"):
            cfg["host"] = get("host").split(",")[0]
        ss["network"] = "xhttp"
        ss["xhttpSettings"] = cfg
        sys.stderr.write("NOTE:транспорт h2 переведён на XHTTP stream-one\n")
    elif net not in ("tcp", "raw", "", None):
        sys.stderr.write("UNSUPPORTED:%s\n" % net)


def apply_tls(ss, get, fallback_sni):
    sec = ss.get("security") or "none"
    if sec in ("", "none", "0"):
        ss["security"] = "none"
        return
    tls = {"serverName": get("sni") or get("host") or fallback_sni or "",
           "fingerprint": get("fp") or "chrome"}
    for src, dst in (("pbk", "publicKey"), ("sid", "shortId"), ("spx", "spiderX")):
        if get(src):
            tls[dst] = get(src)
    if get("alpn"):
        tls["alpn"] = get("alpn").split(",")
    if str(get("allowInsecure") or get("insecure") or "").lower() in ("1", "true"):
        _note_insecure()
    ss["realitySettings" if sec == "reality" else "tlsSettings"] = tls


def _note_insecure():
    """Xray 26 убрал allowInsecure: с ним отвергается весь конфиг. Вместо
    него — pinSHA256 (отпечаток сертификата сервера) или настоящий сертификат."""
    sys.stderr.write("NOTE:allowInsecure пропущен — Xray 26 его не принимает; самоподписанному "
                     "сертификату нужен pinSHA256 в ссылке\n")


def _port_num(value, proto):
    """Порт из ссылки: только ASCII-цифры, 1–65535; пусто — 443. Иначе
    Xray получал порт 0 или 99999 (и отвергал весь конфиг), а «443» из
    не-ASCII цифр падал трассировкой."""
    if value in (None, ""):
        return 443
    if isinstance(value, float) and value.is_integer():     # vmess: "port": 443.0
        value = int(value)
    value = str(value)
    if not re.fullmatch(r"[0-9]{1,9}", value) or not 1 <= int(value) <= 65535:
        die("%s: неверный порт: %s" % (proto, value))
    return int(value)


def _url_port(u, proto):
    """Порт из urlparse; «:0», «:99999» и не-цифры — ошибка, а не 443."""
    _, sep, port = u.netloc.rpartition("@")[2].rpartition(":")
    if not sep or "]" in port:
        return 443
    return _port_num(port, proto)


def tag_for(host):
    return "proxy_" + re.sub(r"[^A-Za-z0-9]", "_", host or "server")


def _hy2_outbound(link):
    """hysteria2:// → outbound Xray 26+: protocol hysteria (version 2) и
    транспорт hysteria; пароль — auth, TLS — SNI, ALPN (h3), ECH, pinSHA256.
    Обфускация salamander — finalmask, порт-хоппинг (mport) не переносится."""
    u = urllib.parse.urlparse(link)
    qs = urllib.parse.parse_qs(u.query)

    def get(k):
        return qs[k][0] if qs.get(k) else None
    host = u.hostname or ""
    auth = urllib.parse.unquote(u.username or "")
    if u.password is not None:
        auth += ":" + urllib.parse.unquote(u.password)
    if not host or not auth:
        die("hysteria2: в ссылке нет адреса или пароля")
    port = _url_port(u, "hysteria2")
    tls = {"serverName": get("sni") or host, "alpn": (get("alpn") or "h3").split(",")}
    if get("pinSHA256"):
        tls["pinnedPeerCertSha256"] = get("pinSHA256")
    if get("ech"):
        tls["echConfigList"] = get("ech")
    if str(get("insecure") or "").lower() in ("1", "true") and not get("pinSHA256"):
        _note_insecure()
    ss = {"network": "hysteria", "hysteriaSettings": {"version": 2, "auth": auth},
          "security": "tls", "tlsSettings": tls}
    if get("obfs"):
        if get("obfs") != "salamander":
            sys.stderr.write("UNSUPPORTED:obfs=%s\n" % get("obfs"))
            die("hysteria2: обфускация %s не поддерживается" % get("obfs"))
        if not get("obfs-password"):
            die("hysteria2: для salamander нужен obfs-password")
        ss["finalmask"] = {"udp": [{"type": "salamander", "settings": {"password": get("obfs-password")}}]}
    if get("mport"):
        sys.stderr.write("NOTE:порт-хоппинг (mport=%s) не переносится — только порт %d\n" % (get("mport"), port))
    return {"protocol": "hysteria", "tag": tag_for(host),
            "settings": {"version": 2, "address": host, "port": port}, "streamSettings": ss}


def _ss_outbound(link):
    """ss:// — SIP002 (метод:пароль в base64 или открыто @хост:порт) и
    старый формат (всё в base64). Плагины (obfs, v2ray-plugin) не переносятся."""
    body = link[5:].split("#", 1)[0]
    body, _, query = body.partition("?")
    body = body.rstrip("/")

    def b64(text):
        text = urllib.parse.unquote(text)
        try:
            return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        dec = b64(userinfo)
        cred = dec if dec and ":" in dec else urllib.parse.unquote(userinfo)
    else:
        dec = b64(body) or ""
        if "@" not in dec:
            die("ss: ссылка не разобрана")
        cred, hostport = dec.rsplit("@", 1)
    method, _, password = cred.partition(":")
    host, _, port = hostport.rpartition(":")
    host = host.strip("[]")
    if not (method and password and host and port):
        die("ss: нужен метод, пароль, адрес и порт")
    port = _port_num(port, "ss")
    if "plugin=" in query:
        sys.stderr.write("UNSUPPORTED:ss-plugin\n")
        die("ss: плагины (obfs, v2ray-plugin) не поддерживаются")
    return {"protocol": "shadowsocks", "tag": tag_for(host),
            "settings": {"servers": [{"address": host, "port": port, "method": method, "password": password}]}}


def link_outbound(link):
    """Ссылка → outbound Xray (dict). Ошибка — die(); замечания (NOTE:,
    UNSUPPORTED:) — в stderr."""
    link = link.strip()
    if link.startswith("vless://"):
        u = urllib.parse.urlparse(link)
        qs = urllib.parse.parse_qs(u.query)

        def get(k):
            return qs[k][0] if qs.get(k) else None
        host = u.hostname or ""
        ob = {"protocol": "vless", "tag": tag_for(host),
              "settings": {"vnext": [{"address": host, "port": _url_port(u, "vless"),
                                      "users": [{"id": urllib.parse.unquote(u.username or ""),
                                                 "encryption": get("encryption") or "none",
                                                 "flow": get("flow") or ""}]}]},
              "streamSettings": {"network": get("type") or "tcp",
                                 "security": get("security") or "none"}}
    elif link.startswith("vmess://"):
        raw = link[8:]
        data = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
        if not isinstance(data, dict):
            die("vmess: внутри ссылки ожидался JSON-объект")

        def get(k):
            v = data.get(k)
            return str(v) if v not in (None, "") else None
        host = str(data.get("add") or "")
        ob = {"protocol": "vmess", "tag": tag_for(host),
              "settings": {"vnext": [{"address": host, "port": _port_num(data.get("port"), "vmess"),
                                      "users": [{"id": data.get("id"),
                                                 "alterId": int(data.get("aid") or 0),
                                                 "security": data.get("scy") or "auto"}]}]},
              "streamSettings": {"network": data.get("net") or "tcp",
                                 "security": data.get("tls") or "none"}}
    elif link.startswith("trojan://"):
        u = urllib.parse.urlparse(link)
        qs = urllib.parse.parse_qs(u.query)

        def get(k):
            return qs[k][0] if qs.get(k) else None
        host = u.hostname or ""
        # Пароль trojan — вся часть до «@»: «p:a@host» — это пароль «p:a»
        password = urllib.parse.unquote(u.username or "")
        if u.password is not None:
            password += ":" + urllib.parse.unquote(u.password)
        ob = {"protocol": "trojan", "tag": tag_for(host),
              "settings": {"servers": [{"address": host, "port": _url_port(u, "trojan"),
                                        "password": password}]},
              "streamSettings": {"network": get("type") or "tcp", "security": get("security") or "tls"}}
    elif link.startswith("ss://"):
        return _ss_outbound(link)
    elif link.startswith(("hysteria2://", "hy2://")):
        return _hy2_outbound(link)
    else:
        die("поддерживаются vless://, vmess://, trojan://, ss://, hysteria2://")
    apply_transport(ob["streamSettings"], ob["streamSettings"]["network"], get)
    apply_tls(ob["streamSettings"], get, host)
    return ob


def cmd_xray_link(link):
    if link == "-":                  # со stdin: в аргументах ссылка видна в списке процессов
        link = sys.stdin.read().strip()
    print(json.dumps(link_outbound(link)))


def cmd_xray_default(path):
    """Начальный конфиг. listen 127.0.0.1 у socks обязателен: иначе на сервере
    появляется открытый SOCKS5-релей без авторизации."""
    jsave(path, {
        "inbounds": [{"listen": "127.0.0.1", "port": 10808, "protocol": "socks",
                      "tag": "socks-in", "settings": {"auth": "noauth", "udp": True},
                      "sniffing": SNIFF}],
        "outbounds": [{"protocol": "freedom", "tag": "direct"}],
        "routing": {"domainStrategy": "AsIs", "rules": []},
    })


def cmd_xray_add(path):
    ob = json.loads(sys.stdin.read())
    conf = jload(path)
    outs = conf.setdefault("outbounds", [])
    if any(o.get("tag") == ob.get("tag") for o in outs):
        die("outbound %s уже есть" % ob.get("tag"), 3)
    at = next((i for i, o in enumerate(outs) if o.get("protocol") == "freedom"), len(outs))
    outs.insert(at, ob)
    # Новая ссылка становится выходом по умолчанию, если балансировщик не
    # включён; клиенты со своим выходом остаются на нём
    for r in conf.get("routing", {}).get("rules", []):
        if set(r.get("inboundTag") or []) & KNOWN_IN and not r.get("balancerTag") \
                and not own_rule(r, XRAY_CLIENT_RULE):
            r["outboundTag"] = ob["tag"]
    # Балансировщик включён — новый выход в нём и в замерах, как и остальные
    routing = conf.get("routing") or {}
    for b in routing.get("balancers") or []:
        if isinstance(b, dict):
            b["selector"] = proxy_tags(conf)
    if routing.get("balancers") and isinstance(conf.get("observatory"), dict):
        conf["observatory"]["subjectSelector"] = proxy_tags(conf)
    jsave(path, conf)


def cmd_xray_del(path, *tags):
    conf = jload(path)
    conf["outbounds"] = [o for o in conf.get("outbounds", []) if o.get("tag") not in tags]
    jsave(path, conf)


XRAY_RESTORE_KEEP = ("outbounds", "routing", "observatory")


def _shown(v, n=40):
    """Имя из чужого файла — для вывода в терминал и бот: без управляющих
    символов и обратной косой (warn печатает через echo -e)."""
    return re.sub(r"[\x00-\x1f\x7f\\]", "?", str(v))[:n]


def cmd_xray_restore_clean(path):
    """Конфиг Xray из бэкапа (бэкап мог прийти чужой, Xray работает от root):
    остаются выходы, маршрутизация и observatory — то, что пишет сама Тулза.
    Входы пересоберёт xray-prepare (SOCKS только на 127.0.0.1); api, stats,
    reverse, log и прочие разделы, правила чужих входов и правила на
    несуществующие выходы — убираются. Правила своего входа tun с чужим тегом
    переводятся на tun-in: входов в конфиге уже нет, и xray-prepare их бы не
    узнал. Кривые записи (не объект, тег — не строка) — тоже убираются, а не
    роняют разбор всего конфига. Печатает, что убрано."""
    conf = jload(path)
    if not isinstance(conf, dict):
        die("не объект JSON")
    is_tag = lambda v: isinstance(v, str) and v != ""          # noqa: E731
    as_list = lambda v: v if isinstance(v, list) else []       # noqa: E731
    # masterKeyLog — запись в любой файл от root: своей такой настройки нет ни у кого.
    # sockopt остаётся: цепочки и метки владелец мог поставить себе сам
    outs = [_sub_strip(o, {"masterkeylog"}) for o in as_list(conf.get("outbounds"))
            if isinstance(o, dict) and (o.get("tag") is None or is_tag(o.get("tag")))]
    tags = {o["tag"] for o in outs if is_tag(o.get("tag"))}
    if not any(is_tag(o.get("tag")) and o.get("protocol") not in SKIP_PROTO for o in outs):
        die("нет выходов")
    inbounds = [i for i in as_list(conf.get("inbounds")) if isinstance(i, dict)]
    tun_tags = {i["tag"] for i in inbounds if i.get("protocol") == "tun" and is_tag(i.get("tag"))}
    known = KNOWN_IN | tun_tags
    routing = conf.get("routing") if isinstance(conf.get("routing"), dict) else {}
    balancers = [b for b in as_list(routing.get("balancers")) if isinstance(b, dict) and is_tag(b.get("tag"))]
    btags = {b["tag"] for b in balancers}
    rules, dropped_rules = [], 0
    for r in as_list(routing.get("rules")):
        inb = r.get("inboundTag") if isinstance(r, dict) else None
        ot = r.get("outboundTag") if isinstance(r, dict) else None
        bt = r.get("balancerTag") if isinstance(r, dict) else None
        if (not isinstance(r, dict)
                or (inb and not (isinstance(inb, list) and all(is_tag(t) for t in inb) and set(inb) & known))
                or (ot and not (is_tag(ot) and ot in tags))
                or (bt and not (is_tag(bt) and bt in btags))):
            dropped_rules += 1
            continue
        if inb:
            r["inboundTag"] = list(dict.fromkeys("tun-in" if t in tun_tags else t for t in inb))
        rules.append(r)
    clean = {"inbounds": [], "outbounds": outs,
             "routing": {"domainStrategy": routing.get("domainStrategy") if is_tag(routing.get("domainStrategy"))
                         else "AsIs", "rules": rules}}
    if balancers:
        clean["routing"]["balancers"] = balancers
    if isinstance(conf.get("observatory"), dict):
        clean["observatory"] = conf["observatory"]
    foreign = [_shown(i.get("tag") or i.get("protocol") or "?") for i in inbounds
               if not (is_tag(i.get("tag")) and i["tag"] in KNOWN_IN) and i.get("protocol") != "tun"]
    gone = ["входы: " + ", ".join(foreign)] if foreign else []
    gone += sorted(_shown(k) for k in conf if k not in XRAY_RESTORE_KEEP + ("inbounds",))
    if dropped_rules:
        gone.append("правил: %d" % dropped_rules)
    xray_rule_tags_unique(clean)
    jsave(path, clean)
    print("; ".join(gone))


def cmd_xray_tags(path):
    for t in proxy_tags(jload(path)):
        print(t)


def _xray_checks(path):
    """Последняя проверка выходов (check.tsv): тег → (мс через выход, мс TCP, когда)."""
    out = {}
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            p = line.rstrip("\n").split("\t")
            if len(p) == 4 and all(re.fullmatch(r"\d{1,12}", v) for v in p[1:]):
                out[p[0]] = tuple(int(v) for v in p[1:])
    except OSError:
        pass
    return out


def _xray_out_rows(conf, names="", check=""):
    """Выходы для карточек панели: тег, протокол, защита, транспорт, адрес, порт,
    имя (у выходов подписки — из неё), мс через выход, мс TCP, когда проверен
    (0 — не ответил / не проверялся) — строки TSV."""
    clean = lambda v: str(v).replace("\t", " ").replace("\n", " ")  # noqa: E731
    known = _sub_names(names) if names else {}
    checks = _xray_checks(check) if check else {}
    rows = []
    for o in conf.get("outbounds", []):
        if not o.get("tag") or o.get("protocol") in SKIP_PROTO:
            continue
        st, sets = o.get("streamSettings") or {}, o.get("settings") or {}
        srv = (sets.get("vnext") or sets.get("servers") or [sets])[0] or {}
        port = srv.get("port") or 0
        ms, tcp, at = checks.get(o["tag"], (0, 0, 0))
        rows.append("\t".join(clean(v) for v in (o["tag"], o.get("protocol", ""), st.get("security") or "none",
                                                st.get("network") or "tcp", srv.get("address", ""),
                                                port if isinstance(port, int) else 0, known.get(o["tag"], ""),
                                                ms, tcp, at)))
    return rows


def cmd_xray_outs(path, names="", check=""):
    """Выходы для карточек панели (TSV, см. _xray_out_rows)."""
    for row in _xray_out_rows(jload(path), names, check):
        print(row)


def cmd_xray_check_conf(path, out, base, *tags):
    """Конфиг проверки выходов: на каждый выход (все или названные) — свой вход
    SOCKS 127.0.0.1:base+номер и правило «вход → выход»; остальные выходы — как
    есть (на них ссылаются цепочки). Печатает «тег<TAB>порт входа<TAB>адрес
    сервера<TAB>порт сервера»; порт 0 — сервер на UDP, TCP-пинга у него нет."""
    conf = jload(path)
    obs = [o for o in conf.get("outbounds", []) if isinstance(o, dict) and o.get("tag")]
    proxies = proxy_tags(conf)
    want = [t for t in (tags or proxies) if t in proxies]
    base, ins, rules, rows = int(base), [], [], []
    for i, t in enumerate(dict.fromkeys(want)):
        port = base + i
        ins.append({"listen": "127.0.0.1", "port": port, "protocol": "socks", "tag": "chk-%d" % i,
                    "settings": {"auth": "noauth"}})
        rules.append({"type": "field", "inboundTag": ["chk-%d" % i], "outboundTag": t})
        ob = next(o for o in obs if o["tag"] == t)
        srv = _sub_servers(ob)
        host, sport = srv[0] if srv else ("", 0)
        if ob.get("protocol") in ("hysteria", "wireguard") \
                or (ob.get("streamSettings") or {}).get("network") in ("hysteria", "kcp", "mkcp", "quic"):
            sport = 0
        rows.append("%s\t%d\t%s\t%s" % (t, port, str(host).replace("\t", " "), sport if isinstance(sport, int) else 0))
    jsave(out, {"log": {"loglevel": "none"}, "inbounds": ins, "outbounds": obs,
                "routing": {"domainStrategy": "AsIs", "rules": rules}})
    if rows:
        print("\n".join(rows))


XRAY_CHECK_URL2 = "http://cp.cloudflare.com/generate_204"


def cmd_xray_check_run(mapfile, url, timeout="8"):
    """Проверить выходы по карте из xray-check-conf, по 16 разом: запрос к url через
    вход SOCKS каждого (мс до ответа, 0 — не ответил) и TCP до сервера (мс, 0 —
    не соединился). Не ответил — ещё раз и другому адресу: один потерянный запрос
    или закрытый у выхода gstatic — не «сервер умер». Печатает «тег<TAB>мс<TAB>мс TCP»."""
    import concurrent.futures as cf
    import socket
    import subprocess
    rows = [ln.rstrip("\n").split("\t") for ln in open(mapfile, encoding="utf-8") if ln.count("\t") == 3]

    def ask(r, url):
        try:
            p = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code} %{time_total}", "--max-time", timeout,
                                "--socks5-hostname", "127.0.0.1:" + r[1], url],
                               capture_output=True, text=True, timeout=float(timeout) + 5)
            code, _, t = p.stdout.strip().partition(" ")
            return max(1, int(float(t) * 1000)) if code in ("204", "200") else 0
        except (subprocess.SubprocessError, ValueError, OSError):
            return 0

    def real(r):
        return ask(r, url) or ask(r, XRAY_CHECK_URL2)

    def tcp(r):
        if not r[2] or not r[3].isdigit() or r[3] == "0":
            return 0
        t = time.monotonic()
        try:
            socket.create_connection((r[2].strip("[]"), int(r[3])), timeout=3).close()
            return max(1, int((time.monotonic() - t) * 1000))
        except (OSError, ValueError):
            return 0

    with cf.ThreadPoolExecutor(16) as ex:
        reals, tcps = list(ex.map(real, rows)), list(ex.map(tcp, rows))
    for r, a, b in zip(rows, reals, tcps):
        print("%s\t%d\t%d" % (r[0], a, b))


def cmd_xray_facts(path, names="", check=""):
    """Сводка конфига Xray одним запуском — для статуса (API и меню), который
    звал на это по Python на каждый пункт: строки «ключ<TAB>значение»:
    bal — балансировщик, main — выход по умолчанию, obs — observatory (JSON),
    line — он же одной строкой, tag — выход (по строке на каждый), out —
    карточка выхода (TSV). Пункт, который не прочитался, пропущен: оболочка
    подставит то же, что при сбое отдельной команды."""
    try:
        conf = jload(path)
    except (OSError, ValueError):
        sys.exit(1)
    one = lambda v: str(v).replace("\n", " ")  # noqa: E731
    out = []
    for key, fn in (("bal", lambda: _xray_balancer(conf)), ("main", lambda: _xray_main(conf)),
                    ("obs", lambda: json.dumps(_obs_info(conf), ensure_ascii=False)),
                    ("line", lambda: _obs_line(_obs_info(conf)))):
        try:
            out.append("%s\t%s" % (key, one(fn())))
        except Exception:  # noqa: BLE001 — как упавшая отдельная команда
            pass
    for key, fn in (("tag", lambda: proxy_tags(conf)), ("out", lambda: _xray_out_rows(conf, names, check))):
        try:
            out += ["%s\t%s" % (key, one(v)) for v in fn()]
        except Exception:  # noqa: BLE001
            pass
    print("\n".join(out))


# ── Подписка ──────────────────────────────────────────────
# Подписка — адрес, по которому провайдер отдаёт список серверов. Форматы:
# base64 строк-ссылок (v2rayN, 3x-ui, Marzban), те же ссылки открытым
# текстом, JSON — массив готовых конфигов Xray (Remnawave, Marzban «v2ray-json»).
# Clash/sing-box и веб-страница — отказ с понятной причиной.
#
# Подписка — чужие данные, а Xray работает от root, поэтому в конфиг идёт
# только выход: протокол, settings, streamSettings без sockopt (метка
# пакетов, привязка к интерфейсу, цепочки dialerProxy поменяли бы маршруты
# сервера), mux. Адрес сервера — внешний: 127.0.0.1, частные и служебные
# сети отбрасываются (иначе Xray ходил бы во внутренние службы сервера).
SUB_TAG = "sub_"
SUB_MAX = 100                                  # серверов из одной подписки
SUB_PROTO = ("vless", "vmess", "trojan", "shadowsocks", "hysteria")
SUB_SCHEMES = ("vless://", "vmess://", "trojan://", "ss://", "hysteria2://", "hy2://")


def _sub_name(text, n=64):
    """Имя из подписки: без управляющих символов и обратной косой (warn печатает через echo -e)."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).replace("\\", "/").strip()[:n]


def _sub_short(text, n=60):
    """Длинный текст — до n знаков по границе слова, с «…»."""
    t = _sub_name(text, 1000)
    if len(t) <= n:
        return t
    cut = t[:n - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut[n // 2:] else cut).rstrip(" ,.;:—-") + "…"


def _sub_link_name(link):
    if link.startswith("vmess://"):
        raw = link[8:]
        try:
            data = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
            return _sub_name(data.get("ps") if isinstance(data, dict) else "")
        except (ValueError, UnicodeDecodeError):
            return ""
    return _sub_name(urllib.parse.unquote(link.split("#", 1)[1]) if "#" in link else "")


def _sub_servers(ob):
    """(адрес, порт) всех серверов выхода: vnext/servers или адрес в settings."""
    st = ob.get("settings") if isinstance(ob.get("settings"), dict) else {}
    lst = st.get("vnext") or st.get("servers") or [st]
    out = []
    for srv in lst if isinstance(lst, list) else []:
        if isinstance(srv, dict):
            out.append((str(srv.get("address") or ""), srv.get("port")))
    return out


def _sub_addr_ok(host):
    """Внешний адрес: домен или глобальный IP. Не 127.0.0.1, не частные сети."""
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    if not h or h == "localhost" or h.endswith(".localhost") or len(h) > 253:
        return False
    try:
        return ipaddress.ip_address(h).is_global
    except ValueError:
        pass
    if re.fullmatch(r"[0-9.]+", h):                 # «1.2.3» и подобное — не адрес
        return False
    return bool(re.fullmatch(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*", h))


# Чего в чужом выходе быть не должно: метка и привязка пакетов, цепочки выходов;
# masterKeyLog — Xray дописывал бы строки в любой файл сервера от root;
# certificateFile и keyFile — чтение любого файла.
SUB_DROP = {"sockopt", "dialerproxy", "masterkeylog", "certificatefile", "keyfile"}


def _sub_strip(obj, drop=SUB_DROP):
    """Без ключей из drop на любой глубине (xhttp extra тоже несёт streamSettings).
    Имена — без регистра, как их читает сам Xray (Go): «SockOpt» для него — тот
    же sockopt; casefold — и для «ſockopt» (Go сводит и такие буквы)."""
    if isinstance(obj, dict):
        return {k: _sub_strip(v, drop) for k, v in obj.items() if k.casefold() not in drop}
    if isinstance(obj, list):
        return [_sub_strip(v, drop) for v in obj]
    return obj


def _sub_twins(obj):
    """Ключ записан дважды, разным регистром: проверили бы один, а Xray взял бы другой."""
    if isinstance(obj, dict):
        return len({k.casefold() for k in obj}) != len(obj) or any(map(_sub_twins, obj.values()))
    return isinstance(obj, list) and any(map(_sub_twins, obj))


def _sub_addrs(obj):
    """Все address на любой глубине: vnext, servers, прямо в settings, downloadSettings у xhttp."""
    if isinstance(obj, list):
        return [a for v in obj for a in _sub_addrs(v)]
    if not isinstance(obj, dict):
        return []
    out = []
    for k, v in obj.items():
        out += [v if isinstance(v, str) else ""] if k.casefold() == "address" and v is not None else _sub_addrs(v)
    return out


SUB_LOCAL_NETS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
    "::/127", "fe80::/10", "fc00::/7")]


def _sub_local_names(hosts, wait=8):
    """Домены, которые ведут на сам сервер или в частную сеть. DNS не ответил
    за wait секунд — не судим: из-за сбоя DNS серверы из списка не выпадают."""
    import socket
    import threading
    bad = set()

    def look(h):
        try:
            for r in socket.getaddrinfo(h, None, type=socket.SOCK_STREAM):
                ip = ipaddress.ip_address(r[4][0].split("%")[0])
                ip = getattr(ip, "ipv4_mapped", None) or ip
                if any(ip.version == n.version and ip in n for n in SUB_LOCAL_NETS):
                    bad.add(h)
        except (OSError, ValueError, UnicodeError):
            pass

    # Потоки-демоны: зависший резолвер не держит разбор подписки
    ths = [threading.Thread(target=look, args=(h,), daemon=True) for h in hosts]
    for t in ths:
        t.start()
    end = time.monotonic() + wait
    for t in ths:
        t.join(max(0, end - time.monotonic()))
    return set(bad)


def _sub_clean(ob):
    """Только выход: протокол, settings, streamSettings (без SUB_DROP), mux. None — не годится."""
    if not isinstance(ob, dict) or ob.get("protocol") not in SUB_PROTO or not isinstance(ob.get("settings"), dict):
        return None
    out = {"protocol": ob["protocol"], "settings": _sub_strip(ob["settings"])}
    for k in ("streamSettings", "mux"):
        if isinstance(ob.get(k), dict):
            out[k] = _sub_strip(ob[k])
    return None if _sub_twins(out) else out


def _sub_b64(text):
    t = re.sub(r"\s+", "", text)
    if not t or not re.fullmatch(r"[A-Za-z0-9+/_=-]+", t):
        return None
    t = t.rstrip("=")
    try:
        raw = base64.urlsafe_b64decode(t.replace("+", "-").replace("/", "_") + "=" * (-len(t) % 4))
        return raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _sub_ident(ob):
    """Один и тот же сервер, даже если выход записан чуть иначе (тот же сервер в
    конфиге-балансировщике и в своём конфиге): протокол, адрес и порт, ключ
    пользователя, транспорт и его путь, защита, SNI и ключ Reality."""
    st = ob.get("settings") if isinstance(ob.get("settings"), dict) else {}
    users = []
    for srv in st.get("vnext") or st.get("servers") or [st]:
        if not isinstance(srv, dict):
            continue
        for u in srv.get("users") if isinstance(srv.get("users"), list) else [srv]:
            if isinstance(u, dict):
                users.append(str(u.get("id") or u.get("password") or u.get("pass") or ""))
    ss = ob.get("streamSettings") if isinstance(ob.get("streamSettings"), dict) else {}
    net = str(ss.get("network") or "tcp")
    sec = ss.get("realitySettings") or ss.get("tlsSettings") or {}
    tr = ss.get(net + "Settings") or {}
    sec = sec if isinstance(sec, dict) else {}
    tr = tr if isinstance(tr, dict) else {}
    return json.dumps([ob.get("protocol"), sorted(map(str, _sub_servers(ob))), sorted(users), net,
                       ss.get("security") or "none", sec.get("serverName"), sec.get("publicKey"),
                       tr.get("path"), tr.get("host"), tr.get("serviceName"), tr.get("mode")],
                      sort_keys=True, default=str)


def _sub_from_json(data):
    """Массив конфигов Xray (или один конфиг) → [(имя, outbound, слабое имя)].
    Конфиг с несколькими серверами (балансировщик «Оптимальная локация») —
    имена «remarks · адрес», слабые: тот же сервер своим конфигом даст своё."""
    confs = data if isinstance(data, list) else [data]
    found = []
    for i, c in enumerate(confs, 1):
        if not isinstance(c, dict):
            continue
        outs = c.get("outbounds")
        if not isinstance(outs, list):
            continue
        if any(isinstance(o, dict) and "type" in o and "protocol" not in o for o in outs):
            die("это подписка sing-box — нужна подписка ссылками (v2rayN) или JSON Xray")
        proxies = [o for o in outs if isinstance(o, dict) and o.get("protocol") in SUB_PROTO]
        name = _sub_name(c.get("remarks")) or "сервер %d" % i
        for j, o in enumerate(proxies):
            if len(proxies) == 1:
                found.append((name, o, False))
                continue
            srv = _sub_servers(o)
            where = _sub_name(srv[0][0], 40) if srv and srv[0][0] else ""
            found.append(("%s · %s" % (name, where or _sub_name(o.get("tag"), 20) or j + 1), o, True))
    return found


def _sub_id(ob):
    return hashlib.sha256(_sub_ident(ob).encode()).hexdigest()[:16]


def _sub_known_tags(prefix, conf, ids):
    """Теги серверов с прошлого раза: отпечаток сервера → тег. Из конфига Xray и
    файла ids («тег<TAB>отпечаток» — там и исключённые)."""
    known = {}
    try:
        for ln in open(ids, encoding="utf-8") if ids else []:
            tag, sep, h = ln.strip().partition("\t")
            if sep and tag.startswith(prefix):
                known[h] = tag
    except (OSError, ValueError):
        pass
    try:
        with open(conf, encoding="utf-8") as f:
            outs = json.load(f).get("outbounds") or []
        mine = {_sub_id(o): o["tag"] for o in outs if isinstance(o, dict) and str(o.get("tag") or "").startswith(prefix)}
    except (OSError, ValueError, AttributeError, TypeError):
        mine = {}
    # Расходятся (восстановлен бэкап) — прав конфиг: по его тегам записаны клиенты
    known = {h: t for h, t in known.items() if t not in mine.values()}
    known.update(mine)
    return known


def cmd_xray_sub_parse(body, out, prefix=SUB_TAG, conf="", ids=""):
    """Тело подписки → JSON {format, items: [{name, ob}], skipped, notes}. prefix —
    начало тегов этой подписки (sub_, sub2_…); conf и ids — конфиг Xray и файл
    отпечатков: сервер сохраняет тег с прошлого раза, где бы он ни стоял в списке."""
    if not re.fullmatch(r"sub[2-9]?_", prefix):
        die("префикс тегов подписки: sub_ или sub2_…sub9_")
    import contextlib
    import io
    raw = open(body, "rb").read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        die("ответ подписки — не текст")
    head = text.lstrip()[:512].lower()
    if not head:
        die("подписка пустая")
    if head.startswith("<") or "<html" in head:
        die("по адресу — веб-страница, а не подписка: нужен адрес подписки (ссылка «для приложения»)")
    if re.match(r"(proxies|proxy-groups|port|mixed-port)\s*:", head) or "\nproxies:" in text[:4096]:
        die("это подписка Clash — нужна подписка ссылками (v2rayN) или JSON Xray")
    # stubs — имена пропущенных записей: у провайдера, который не признал
    # приложение, вместо серверов заглушки с текстом («Обновите приложение»)
    pairs, skipped, notes, fmt, stubs = [], 0, [], "", []
    if head[0] in "[{":
        try:
            data = json.loads(text)
        except ValueError:
            die("ответ подписки — сломанный JSON")
        pairs, fmt = _sub_from_json(data), "json"
        lines = []
    else:
        lines = text.splitlines()
        if not any("://" in ln for ln in lines):
            dec = _sub_b64(text)
            if dec is None or "://" not in dec:
                die("ответ подписки не разобран: ни ссылок, ни base64 со ссылками")
            lines, fmt = dec.splitlines(), "base64"
        else:
            fmt = "links"
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if not ln.startswith(SUB_SCHEMES):
            skipped += 1
            if "://" in ln:
                stubs.append(_sub_link_name(ln))
            if "://" in ln and len(notes) < 5:
                notes.append("пропущено: %s://…" % _sub_name(ln.split("://", 1)[0], 16))
            continue
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                ob = link_outbound(ln)
        except SystemExit:
            skipped += 1
            stubs.append(_sub_link_name(ln))
            if len(notes) < 5:
                why = (err.getvalue().strip().splitlines() or ["не разобрана"])[-1]
                notes.append("%s: %s" % (_sub_link_name(ln) or "ссылка", _sub_name(why, 80)))
            continue
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            skipped += 1
            stubs.append(_sub_link_name(ln))
            continue
        if "UNSUPPORTED:" in err.getvalue():
            skipped += 1
            stubs.append(_sub_link_name(ln))
            continue
        pairs.append((_sub_link_name(ln), ob, False))
    items, seen = [], {}
    pairs = [(name, _sub_clean(ob), weak) for name, ob, weak in pairs]
    names = {str(a).strip().strip("[]").lower().rstrip(".") for _, ob, _ in pairs[:SUB_MAX * 3] if ob for a in _sub_addrs(ob)}
    local = _sub_local_names(sorted(h for h in names if _sub_addr_ok(h) and not re.fullmatch(r"[0-9.]+|.*:.*", h)))
    for name, ob, weak in pairs:
        servers = _sub_servers(ob) if ob else []
        if not ob or not servers or not all(
                _sub_addr_ok(h) and h.strip().lower().rstrip(".") not in local
                for h in [h for h, _ in servers] + _sub_addrs(ob)):
            skipped += 1
            stubs.append(name)
            if ob and len(notes) < 5:
                notes.append("%s: адрес сервера внутренний или пустой" % (name or "сервер"))
            continue
        key = _sub_ident(ob)
        if key in seen:
            # Тот же сервер своим конфигом после балансировщика — его имя и выход
            if seen[key]["weak"] and not weak:
                seen[key].update(name=name, ob=ob, weak=False)
            continue
        if len(items) >= SUB_MAX:
            notes.append("серверов больше %d — взяты первые %d" % (SUB_MAX, SUB_MAX))
            break
        seen[key] = {"name": name, "ob": ob, "weak": weak}
        items.append(seen[key])
    for it in items:
        it.pop("weak", None)
    if not items:
        said = []
        for t in stubs:
            t = _sub_short(t, 60)
            if t and t not in said:
                said.append(t)
        die("в подписке нет серверов, которые понимает Xray" + (" (пропущено: %d)" % skipped if skipped else "")
            + (": " + ", ".join("«%s»" % t for t in said[:3]) if said else ""))
    # Несколько серверов на одном адресе и порту (CDN) различаются номером _2, _3.
    # Номер — за сервером, а не за местом в списке: провайдер переставил строки —
    # клиенты и исключения остаются на своих серверах
    known, taken = _sub_known_tags(prefix, conf, ids), set()
    for it in items:
        host, port = _sub_servers(it["ob"])[0]
        it["id"] = _sub_id(it["ob"])
        it["base"] = prefix + re.sub(r"[^A-Za-z0-9]", "_", host.strip("[]"))[:40] + "_" + re.sub(r"[^0-9]", "", str(port))[:5]
        it["name"] = it["name"] or "%s:%s" % (host, port)
        tag = known.get(it["id"], "")
        if re.fullmatch(re.escape(it["base"]) + r"(_\d+)?", tag) and tag not in taken:
            it["tag"] = tag
            taken.add(tag)
    for it in items:
        base, i = it.pop("base"), 2
        tag = it.get("tag") or base
        while "tag" not in it and tag in taken:
            tag, i = "%s_%d" % (base, i), i + 1
        taken.add(tag)
        it["ob"]["tag"] = it["tag"] = tag
    jsave(out, {"format": fmt, "items": items, "skipped": skipped, "notes": notes})


def _sub_header(text, name):
    """Последнее значение заголовка (после редиректов — последний ответ)."""
    blocks = re.split(r"\r?\n\r?\n", text.strip())
    for line in (blocks[-1] if blocks else "").splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip().lower() == name:
            return v.strip()
    return ""


def cmd_xray_sub_meta(headers):
    """Заголовки ответа → строки КЛЮЧ=значение: трафик и срок (subscription-userinfo),
    интервал обновления в часах (profile-update-interval), название (profile-title)."""
    text = read(headers) if os.path.exists(headers) else ""
    info = {}
    for part in _sub_header(text, "subscription-userinfo").split(";"):
        k, _, v = part.strip().partition("=")
        if k.strip().lower() in ("upload", "download", "total", "expire") and re.fullmatch(r"\s*\d{1,20}(\.\d+)?\s*", v):
            info[k.strip().lower()] = int(float(v))
    iv = _sub_header(text, "profile-update-interval")
    hours = int(iv) if re.fullmatch(r"\d{1,4}", iv) else 0
    title = _sub_header(text, "profile-title")
    if title.lower().startswith("base64:"):
        title = _sub_b64(title[7:]) or ""
    print("UP=%d" % info.get("upload", 0))
    print("DOWN=%d" % info.get("download", 0))
    print("TOTAL=%d" % info.get("total", 0))
    print("EXPIRE=%d" % info.get("expire", 0))
    print("INTERVAL=%d" % (min(max(hours, 1), 24) if hours else 0))
    print("TITLE=%s" % _sub_name(title, 48))


def cmd_xray_sub_probe(parsed, out, idx=""):
    """Конфиг для `xray run -test`: все выходы подписки или один (номер с 0)."""
    items = jload(parsed)["items"]
    obs = [it["ob"] for it in items] if idx == "" else [items[int(idx)]["ob"]]
    jsave(out, {"log": {"loglevel": "none"},
                "inbounds": [{"listen": "127.0.0.1", "port": 10808, "protocol": "socks",
                              "tag": "probe-in", "settings": {"auth": "noauth"}}],
                "outbounds": obs + [{"protocol": "freedom", "tag": "direct"}]})


def cmd_xray_sub_hash(parsed):
    """Отпечаток списка серверов — без порядка и имён."""
    obs = sorted(json.dumps(it["ob"], sort_keys=True) for it in jload(parsed)["items"])
    print(hashlib.sha256("\n".join(obs).encode()).hexdigest()[:32])


def cmd_xray_sub_drop(parsed, *idxs):
    """Убрать выходы, которых этот Xray не принимает (номера с 0); печатает их имена."""
    data = jload(parsed)
    bad = {int(i) for i in idxs}
    for i in sorted(bad):
        print(_sub_name(data["items"][i]["name"], 40))
    data["items"] = [it for i, it in enumerate(data["items"]) if i not in bad]
    data["skipped"] = data.get("skipped", 0) + len(bad)
    jsave(parsed, data)


def _sub_filter_words(text):
    """Фильтр по имени: слова через запятую или «|» — без регистра, частью имени."""
    return [w.strip().lower() for w in re.split(r"[,|]", text or "") if w.strip()]


def cmd_xray_sub_skip(parsed, allfile, skipfile, text=""):
    """Исключить серверы подписки: теги из skipfile (по строке) и те, в имени
    которых есть слово фильтра. В allfile — все серверы «тег<TAB>имя<TAB>исключён
    руками<TAB>фильтром» (выбор в боте и панели). Все исключены — отказ."""
    data = jload(parsed)
    skip = set()
    try:
        skip = {ln.strip() for ln in open(skipfile, encoding="utf-8") if ln.strip()}
    except OSError:
        pass
    words = _sub_filter_words(text)
    keep, rows = [], []
    for it in data["items"]:
        man = it["tag"] in skip
        flt = any(w in it["name"].lower() for w in words)
        rows.append("%s\t%s\t%d\t%d\n" % (it["tag"], _sub_name(it["name"]).replace("\t", " "), man, flt))
        if not (man or flt):
            keep.append(it)
    write_atomic(allfile, "".join(rows), 0o600)
    write_atomic(allfile + ".ids", "".join("%s\t%s\n" % (it["tag"], it.get("id", "")) for it in data["items"]), 0o600)
    if data["items"] and not keep:
        die("все серверы подписки исключены — оставь хотя бы один")
    data["excluded"] = len(data["items"]) - len(keep)
    data["items"] = keep
    jsave(parsed, data)


def cmd_xray_sub_apply(path, parsed, names, prefix=SUB_TAG):
    """Выходы подписки (теги prefix…: sub_, sub2_…) — заменить новыми; parsed «-» — убрать все.
    Остальные выходы не трогаются. Выход по умолчанию, ушедший из подписки, —
    первый новый; балансировщик и замеры — по всем выходам. Печатает JSON:
    changed, gone (ушедшие теги), count."""
    conf = jload(path)
    items = jload(parsed)["items"] if parsed != "-" else []
    outs = [o for o in conf.get("outbounds") or [] if isinstance(o, dict)]
    if not re.fullmatch(r"sub[2-9]?_", prefix):
        die("префикс тегов подписки: sub_ или sub2_…sub9_")
    old = [o for o in outs if str(o.get("tag") or "").startswith(prefix)]
    new = [it["ob"] for it in items]
    keep = [o for o in outs if not str(o.get("tag") or "").startswith(prefix)]
    at = next((i for i, o in enumerate(keep) if o.get("protocol") == "freedom"), len(keep))
    keep[at:at] = new
    conf["outbounds"] = keep
    new_tags = [o["tag"] for o in new]
    gone = sorted({o.get("tag") for o in old} - set(new_tags))
    routing = conf.setdefault("routing", {})
    rules = routing.setdefault("rules", [])
    tags = proxy_tags(conf)
    main = _xray_main_rule(rules)
    if main is not None and not main.get("balancerTag") and main.get("outboundTag") not in tags and new_tags:
        main["outboundTag"] = new_tags[0]
    for b in routing.get("balancers") or []:
        if isinstance(b, dict):
            b["selector"] = list(tags)
    if isinstance(conf.get("observatory"), dict):
        conf["observatory"]["subjectSelector"] = list(tags)
    # Тот же набор в другом порядке — не повод перезапускать туннель
    as_set = lambda obs: sorted(json.dumps(o, sort_keys=True) for o in obs)     # noqa: E731
    changed = as_set(old) != as_set(new)
    if changed:
        jsave(path, conf)
    write_atomic(names, "".join("%s\t%s\n" % (it["tag"], _sub_name(it["name"]).replace("\t", " "))
                                for it in items), 0o600)
    print(json.dumps({"changed": changed, "gone": gone, "count": len(new)}))


def _sub_names(paths):
    """Имена серверов подписок: tag → имя; paths — файлы через «:» (несколько подписок)."""
    names = {}
    for path in (paths or "").split(":"):
        try:
            for line in open(path, encoding="utf-8", errors="replace"):
                tag, sep, name = line.rstrip("\n").partition("\t")
                if sep:
                    names[tag] = name
        except OSError:
            pass
    return names


def probe_conf(outbound):
    return {"log": {"loglevel": "none"},
            "inbounds": [{"listen": "127.0.0.1", "port": 10808, "protocol": "socks",
                          "tag": "probe-in", "settings": {"auth": "noauth"}}],
            "outbounds": [outbound, {"protocol": "freedom", "tag": "direct"}]}


def cmd_xray_probe(out):
    """Конфиг для `xray run -test` из одного outbound (stdin)."""
    jsave(out, probe_conf(json.loads(sys.stdin.read())))


def cmd_xray_probe_tag(path, tag, out):
    ob = next((o for o in jload(path).get("outbounds", []) if o.get("tag") == tag), None)
    if ob is None:
        die("нет outbound %s" % tag, 2)
    jsave(out, probe_conf(ob))


def cmd_xray_test_copy(src, dst):
    """Копия конфига для `xray run -test`. Проверка с inbound tun создаёт
    устройство, а xray0 занят работающим Xray («device or resource busy») —
    у копии tun получает своё имя и адрес."""
    conf = jload(src)
    for i, ib in enumerate(x for x in conf.get("inbounds") or [] if x.get("protocol") == "tun"):
        st = ib.setdefault("settings", {})
        st["name"] = "xrt" + secrets.token_hex(3)
        st["address"] = ["198.18.%d.1/30" % (250 + i % 4)]
    jsave(dst, conf)


def xray_tun_named(tun):
    """Имя устройства входа tun — всегда xray0. До Xray 26.6 включительно оно
    и было по умолчанию, с 26.7 без имени устройство называется случайно
    (utun10…utun1024): awg2 не дожидался xray0 и выключал туннель. Поле name
    есть во всех версиях со входом tun. True — имя пришлось поставить."""
    st = tun.get("settings")
    if not isinstance(st, dict):
        st = tun["settings"] = {}
    if st.get("name") == XRAY_IF:
        return False
    st["name"] = XRAY_IF
    return True


def cmd_xray_compat(path):
    """Готовый конфиг — под новые версии Xray; зовётся при обновлении awg2 и
    самого Xray: служба, перезапущенная на новом Xray (сбой, перезагрузка),
    иначе подняла бы utunN или не запустилась из-за повторов ruleTag."""
    try:
        conf = jload(path)
    except Exception:
        return
    if not isinstance(conf, dict):
        return
    changed = [xray_tun_named(i) for i in conf.get("inbounds") or []
               if isinstance(i, dict) and i.get("protocol") == "tun"]
    if xray_rule_tags_unique(conf) or any(changed):
        jsave(path, conf)


def cmd_xray_tun_probe(out):
    jsave(out, {"log": {"loglevel": "none"},
                "inbounds": [{"protocol": "tun", "tag": "tun-probe",
                              "settings": {"mtu": 1500, "stack": "gvisor",
                                           "address": ["172.16.250.1/30"]}}],
                "outbounds": [{"protocol": "freedom", "tag": "direct"}]})


# Observatory (leastPing / leastLoad): URL и интервал проверки выходов.
# Значения по умолчанию — как ставила Тулза раньше; свои — через
# xray-observatory-set и не сбрасываются при смене стратегии на least*.
XRAY_OBS_URL = "https://www.google.com/generate_204"
XRAY_OBS_INTERVAL = "1m"
# Допустимые интервалы: ввод → нормализованная строка для Xray
XRAY_OBS_INTERVALS = {
    "10": "10s", "10s": "10s",
    "15": "15s", "15s": "15s",
    "30": "30s", "30s": "30s",
    "60": "1m", "60s": "1m", "1m": "1m",
    "120": "2m", "120s": "2m", "2m": "2m",
}


def _obs_url_ok(url):
    if not isinstance(url, str) or not (8 <= len(url) <= 512) or any(c.isspace() for c in url):
        return False
    p = urllib.parse.urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc) and not p.netloc.startswith(".")


def _obs_interval_norm(raw):
    return XRAY_OBS_INTERVALS.get(str(raw).strip().lower())


def _obs_concurrency_norm(raw):
    v = str(raw).strip().lower()
    if v in ("1", "on", "true", "yes"):
        return True
    if v in ("0", "off", "false", "no"):
        return False
    return None


def _observatory(tags, prev=None):
    """Блок observatory для leastPing/leastLoad. prev — прежние настройки
    (чтобы смена стратегии не затирала URL/интервал/concurrency). Замеры — все
    разом, пока не выключено явно (false): по одному Xray ждёт интервал после
    каждого выхода, и с подпиской на 30 серверов умерший числился бы живым полчаса."""
    prev = prev if isinstance(prev, dict) else {}
    url = prev.get("probeUrl") if _obs_url_ok(prev.get("probeUrl")) else XRAY_OBS_URL
    interval = _obs_interval_norm(prev.get("probeInterval")) or XRAY_OBS_INTERVAL
    return {"subjectSelector": list(tags), "probeUrl": url, "probeInterval": interval,
            "enableConcurrency": prev.get("enableConcurrency") is not False}


def _obs_info(conf):
    """Сводка observatory для API/UI: on — блок есть (leastPing/leastLoad)."""
    obs = conf.get("observatory") if isinstance(conf, dict) else None
    if not isinstance(obs, dict):
        return {"on": False, "probeUrl": XRAY_OBS_URL, "probeInterval": XRAY_OBS_INTERVAL,
                "enableConcurrency": False}
    return {"on": True,
            "probeUrl": obs.get("probeUrl") if _obs_url_ok(obs.get("probeUrl")) else XRAY_OBS_URL,
            "probeInterval": _obs_interval_norm(obs.get("probeInterval")) or XRAY_OBS_INTERVAL,
            "enableConcurrency": obs.get("enableConcurrency") is True}


def cmd_xray_balancer(path, strategy):
    if strategy not in ("random", "roundRobin", "leastPing", "leastLoad", "off"):
        die("стратегия: random|roundRobin|leastPing|leastLoad|off")
    conf = jload(path)
    tags = proxy_tags(conf)
    routing = conf.setdefault("routing", {})
    rules = routing.setdefault("rules", [])
    rule = next((r for r in rules if r.get("balancerTag") == "balancer"), None) or _xray_main_rule(rules)
    if strategy == "off":
        routing.pop("balancers", None)
        conf.pop("observatory", None)
        for r in rules:
            if r.pop("balancerTag", None) and tags:
                r["outboundTag"] = tags[0]
    else:
        if len(tags) < 2:
            die("нужно минимум 2 proxy-outbound")
        routing["balancers"] = [{"tag": "balancer", "selector": tags,
                                 "strategy": {"type": strategy}}]
        if rule is None:
            rule = {"type": "field", "inboundTag": ["socks-in"]}
            rules.append(rule)
        rule.pop("outboundTag", None)
        rule["balancerTag"] = "balancer"
        # leastPing/leastLoad выбирают по замерам observatory
        if strategy in ("leastPing", "leastLoad"):
            conf["observatory"] = _observatory(tags, conf.get("observatory"))
        else:
            conf.pop("observatory", None)
    jsave(path, conf)


def _xray_balancer(conf):
    b = conf.get("routing", {}).get("balancers") or []
    return b[0].get("strategy", {}).get("type", "random") if b else "off"


def cmd_xray_balancer_get(path):
    print(_xray_balancer(jload(path)))


def _obs_line(info):
    host = info["probeUrl"].split("://", 1)[-1][:40]
    extra = " · параллельно" if info["enableConcurrency"] else ""
    return "%s · %s%s" % (info["probeInterval"], host, extra)


def cmd_xray_observatory_get(path, fmt="json"):
    """json — для API; shell — url<TAB>interval<TAB>0|1; line — одна строка статуса."""
    info = _obs_info(jload(path))
    if fmt == "shell":
        print("%s\t%s\t%d" % (info["probeUrl"], info["probeInterval"],
                              1 if info["enableConcurrency"] else 0))
        return
    if fmt == "line":
        print(_obs_line(info))
        return
    if fmt != "json":
        die("формат: json|shell|line")
    print(json.dumps(info, ensure_ascii=False))


def cmd_xray_observatory_set(path, field, value):
    """Правка observatory: url | interval | concurrency. Только при leastPing/leastLoad."""
    conf = jload(path)
    bal = (conf.get("routing") or {}).get("balancers") or []
    strategy = (bal[0].get("strategy") or {}).get("type") if bal else "off"
    if strategy not in ("leastPing", "leastLoad"):
        die("observatory — только при leastPing или leastLoad")
    tags = proxy_tags(conf)
    if len(tags) < 2:
        die("нужно минимум 2 proxy-outbound")
    obs = _observatory(tags, conf.get("observatory"))
    if field == "url":
        if not _obs_url_ok(value):
            die("url: http(s)://… без пробелов, до 512 символов")
        obs["probeUrl"] = value
    elif field == "interval":
        norm = _obs_interval_norm(value)
        if not norm:
            die("interval: 10s|15s|30s|1m|2m")
        obs["probeInterval"] = norm
    elif field == "concurrency":
        on = _obs_concurrency_norm(value)
        if on is None:
            die("concurrency: on|off")
        obs["enableConcurrency"] = on
    else:
        die("поле: url|interval|concurrency")
    conf["observatory"] = obs
    jsave(path, conf)
    print(json.dumps(_obs_info(conf), ensure_ascii=False))


XRAY_CLIENT_RULE = "client-out"
XRAY_RU_RULE = "ru-direct"


def own_rule(r, base):
    """Правило Тулзы этого вида: ruleTag «base» или «base-…» (суффиксы — см.
    xray_rule_tags_unique)."""
    t = r.get("ruleTag") if isinstance(r, dict) else None
    return isinstance(t, str) and (t == base or t.startswith(base + "-"))


def xray_rule_tags_unique(conf):
    """С Xray 26.9 повтор ruleTag отвергает весь конфиг («duplicate ruleTag»);
    раньше это проверялось только при добавлении правил через API. Прежние
    версии Тулзы ставили один тег на оба правила «РФ напрямую» и на все
    правила клиентов со своим выходом. Свои правила получают номера, чужие
    повторы — суффикс «-2», «-3»… True — что-то пришлось переименовать."""
    routing = conf.get("routing")
    rules = routing.get("rules") if isinstance(routing, dict) else None
    if not isinstance(rules, list):
        return False
    rules = [r for r in rules if isinstance(r, dict)]
    changed, n = False, 0
    for r in rules:
        if own_rule(r, XRAY_CLIENT_RULE):
            n += 1
            want = "%s-%d" % (XRAY_CLIENT_RULE, n)
        elif r.get("ruleTag") == XRAY_RU_RULE and r.get("ip"):
            want = XRAY_RU_RULE + "-ip"
        else:
            continue
        if r["ruleTag"] != want:
            r["ruleTag"] = want
            changed = True
    taken = {r["ruleTag"] for r in rules if isinstance(r.get("ruleTag"), str)}
    seen = set()
    for r in rules:
        t = r.get("ruleTag")
        if not isinstance(t, str) or not t:
            continue
        if t in seen:
            i = 2
            while "%s-%d" % (t, i) in taken:
                i += 1
            t = r["ruleTag"] = "%s-%d" % (t, i)
            taken.add(t)
            changed = True
        seen.add(t)
    return changed


def cmd_xray_ru(path, mode):
    """РФ-сайты напрямую: .ru/.su/.рф, «только из РФ» и РФ-IP идут в direct.
    Правила встают над первым правилом, ведущим в туннель, — блокировки выше
    остаются выше."""
    conf = jload(path)
    routing = conf.setdefault("routing", {})
    rules = [r for r in routing.get("rules", []) if not own_rule(r, XRAY_RU_RULE)]
    if mode == "on":
        outs = conf.setdefault("outbounds", [])
        if not any(o.get("tag") == "direct" for o in outs):
            outs.append({"protocol": "freedom", "tag": "direct"})
        proxy = set(proxy_tags(conf))
        at = next((i for i, r in enumerate(rules)
                   if r.get("balancerTag") or r.get("outboundTag") in proxy
                   or r.get("outboundTag") == "proxy"), len(rules))
        rules[at:at] = [
            {"type": "field", "ruleTag": XRAY_RU_RULE, "outboundTag": "direct",
             "domain": ["domain:ru", "domain:su", "domain:xn--p1ai",
                        "ext:geosite_RU.dat:ru-available-only-inside"]},
            {"type": "field", "ruleTag": XRAY_RU_RULE + "-ip", "outboundTag": "direct",
             "ip": ["ext:geoip_RU.dat:ru"]},
        ]
    routing["rules"] = rules
    jsave(path, conf)


def _xray_main_rule(rules):
    """Правило, ведущее весь вход туннеля в выход по умолчанию или балансировщик."""
    return next((r for r in rules if set(r.get("inboundTag") or []) & KNOWN_IN
                 and not own_rule(r, XRAY_CLIENT_RULE)), None)


def cmd_xray_main(path, tag):
    """Выход по умолчанию для клиентов без своего выхода; балансировщик выключается."""
    conf = jload(path)
    if tag not in proxy_tags(conf):
        die("выхода %s нет" % tag, 2)
    routing = conf.setdefault("routing", {})
    rules = routing.setdefault("rules", [])
    routing.pop("balancers", None)
    conf.pop("observatory", None)
    rule = _xray_main_rule(rules)
    if rule is None:
        rule = {"type": "field", "inboundTag": ["socks-in"]}
        rules.append(rule)
    rule.pop("balancerTag", None)
    rule["outboundTag"] = tag
    jsave(path, conf)


def _xray_main(conf):
    rule = _xray_main_rule(conf.get("routing", {}).get("rules", []))
    return "balancer" if rule and rule.get("balancerTag") else (rule or {}).get("outboundTag", "")


def cmd_xray_main_get(path):
    print(_xray_main(jload(path)))


def cmd_xray_prepare(path, mode, peers=""):
    """Привести конфиг к режиму входа: native (inbound tun в самом Xray) или
    tun2socks (только SOCKS на 127.0.0.1:10808, xray0 поднимает tun2socks).
    Заодно чинит висячие ссылки на удалённые outbounds и балансировщик —
    с ними Xray отвергает конфиг целиком.

    peers — список клиентов Xray («IP» или «IP|выход»): клиентам со своим
    выходом — правила по адресу (source) перед общим правилом. Только для
    native: inbound tun видит адрес клиента (перед xray0 нет NAT), а через
    tun2socks все соединения приходят с 127.0.0.1."""
    conf = jload(path)
    routing = conf.setdefault("routing", {})
    routing["rules"] = [r for r in routing.get("rules") or [] if not own_rule(r, XRAY_CLIENT_RULE)]
    inb = [i for i in conf.get("inbounds") or []
           if not (i.get("tag") == "xray0" and i.get("protocol") == "dokodemo-door")]
    socks = next((i for i in inb if i.get("tag") == "socks-in"), None)
    if socks is None:
        socks = {"protocol": "socks", "tag": "socks-in",
                 "settings": {"auth": "noauth", "udp": True}, "sniffing": SNIFF}
        inb.append(socks)
    socks["listen"] = "127.0.0.1"
    socks["port"] = socks.get("port") or 10808
    tun = next((i for i in inb if i.get("protocol") == "tun"), None)
    # Тег входа tun — всегда свой: с чужим («tun» из правленного руками или
    # восстановленного конфига) общее правило переставало узнаваться, и
    # каждый проход дописывал новое, а старое продолжало вести в прежний выход
    known = set(KNOWN_IN)
    if tun is not None and tun.get("tag"):
        known.add(tun["tag"])
    if mode == "native":
        if tun is None:
            tun = {"protocol": "tun", "tag": "tun-in",
                   "settings": {"mtu": 1200, "stack": "gvisor", "address": ["172.16.250.1/30"]},
                   "sniffing": SNIFF}
            inb.insert(0, tun)
        tun["tag"] = "tun-in"
        xray_tun_named(tun)
        want = tun["tag"]
    else:
        inb = [i for i in inb if i.get("protocol") != "tun"]
        want = "socks-in"
    conf["inbounds"] = inb
    # SOCKS — туда же, куда клиенты: через него awg2 проверяет, идёт ли трафик.
    # Без правила Xray брал первый выход списка, а не выбранный — и туннель с
    # рабочим выходом «не поднимался» из-за чужого мёртвого (и наоборот)
    want_in = list(dict.fromkeys([want, "socks-in"]))

    routing = conf.setdefault("routing", {})
    routing.setdefault("domainStrategy", "AsIs")
    rules = routing.setdefault("rules", [])
    touched = False
    for r in rules:
        tags = r.get("inboundTag")
        if isinstance(tags, list) and any(t in known for t in tags):
            r["inboundTag"] = list(want_in)
            touched = True
    ptags = proxy_tags(conf)
    if not touched:
        rules.append({"type": "field", "inboundTag": list(want_in),
                      "outboundTag": ptags[0] if ptags else "proxy"})

    existing = {o.get("tag") for o in conf.get("outbounds", []) if o.get("tag")}
    balancers = routing.get("balancers") or []
    for b in balancers:
        b["selector"] = [t for t in (b.get("selector") or []) if t in existing]
    # Балансировать между одним выходом нечего
    balancers = [b for b in balancers if len(b["selector"]) >= 2]
    if balancers:
        routing["balancers"] = balancers
    else:
        routing.pop("balancers", None)
    obs = conf.get("observatory")
    if obs and balancers:
        obs["subjectSelector"] = [t for t in obs.get("subjectSelector") or [] if t in existing]
        obs.setdefault("enableConcurrency", True)       # прежние версии: см. _observatory
    elif obs:
        conf.pop("observatory")
    btags = {b.get("tag") for b in balancers}
    for r in rules:
        if r.get("balancerTag") and r["balancerTag"] not in btags:
            r.pop("balancerTag")
        ot = r.get("outboundTag")
        if not r.get("balancerTag") and (not ot or ot not in existing):
            if ptags:
                r["outboundTag"] = ptags[0]
            else:
                r.pop("outboundTag", None)
    rules = [r for r in rules if r.get("outboundTag") or r.get("balancerTag")]
    lst = _peers_list(peers) if peers and mode == "native" else None
    # Клиенты WG + обфускатора со своим выходом — рядом, в «<список>.wgobf»
    wlst = _peers_list(peers + ".wgobf") if peers and mode == "native" else None
    if wlst:
        lst = dict(lst or {}, **wlst)
    if lst:
        by_tag = {}
        for ip, tag in lst.items():
            if tag in existing and tag in ptags:
                by_tag.setdefault(tag, []).append(ip)
        main = _xray_main_rule(rules)
        at = rules.index(main) if main in rules else len(rules)
        rules[at:at] = [{"type": "field", "ruleTag": "%s-%d" % (XRAY_CLIENT_RULE, n), "inboundTag": [want],
                         "source": sorted(ips, key=lambda x: [int(p) for p in x.split(".")] if x.count(".") == 3 else [0]),
                         "outboundTag": tag} for n, (tag, ips) in enumerate(by_tag.items(), 1)]
    routing["rules"] = rules
    xray_rule_tags_unique(conf)
    jsave(path, conf)


# ════════════════════════ DPI-тест ════════════════════════
def pcap_payloads(path):
    out = []
    with open(path, "rb") as f:
        if len(f.read(24)) < 24:
            return out
        while True:
            ph = f.read(16)
            if len(ph) < 16:
                break
            pkt = f.read(struct.unpack("<I", ph[8:12])[0])
            if len(pkt) < 42 or struct.unpack(">H", pkt[12:14])[0] != 0x0800:
                continue
            udp = 14 + (pkt[14] & 0x0F) * 4
            if udp + 8 > len(pkt):
                continue
            ln = struct.unpack(">H", pkt[udp + 4:udp + 6])[0]
            p = pkt[udp + 8:udp + ln]
            if len(p) >= 10:
                out.append(p)
    return out


def detect(p):
    for m in (b"REGISTER", b"INVITE", b"OPTIONS", b"SIP/2.0"):
        if p.startswith(m):
            return "sip", "SIP %s (%dB)" % (m.decode(), len(p))
    if p[0] == 0x16 and p[1:3] in (b"\xfe\xfd", b"\xfe\xff"):
        return "dtls", "DTLS handshake (%dB)" % len(p)
    if p.startswith(b"M-SEARCH"):
        return "ssdp", "SSDP M-SEARCH (%dB)" % len(p)
    if len(p) >= 20 and p[4:8] == b"\x21\x12\xa4\x42":
        mt = struct.unpack(">H", p[0:2])[0]
        if mt in (0x0001, 0x000A):
            kind = "TURN Allocate" if mt == 0x000A else "STUN Binding"
            ml = struct.unpack(">H", p[2:4])[0]
            if 20 + ml < len(p) and p[20 + ml] == 0x16:
                return "webrtc", "WebRTC: %s + DTLS (%dB)" % (kind, len(p))
            return "stun", "%s (%dB)" % (kind, len(p))
    if len(p) == 48 and p[0] == 0x23 and p[12:16] == b"INIT":
        return "ntp", "NTP client (%dB)" % len(p)
    if len(p) >= 13 and (p[2] >> 7) == 0 and ((p[2] >> 3) & 0xF) == 0 \
            and 1 <= struct.unpack(">H", p[4:6])[0] <= 10 and 1 <= p[12] <= 63:
        return "dns", "DNS query (%dB)" % len(p)
    fb = p[0]
    if (fb >> 6) == 3 and len(p) >= 7 and p[1:5].hex() in ("00000001", "6b3343cf") and 1 <= p[5] <= 20:
        return "quic", "QUIC Initial (%dB)" % len(p)
    # Узко по длинам генератора: 0x80 в первом байте бывает и у данных AWG
    if len(p) in (172, 108) and p[0] == 0x80 and (p[1] & 0x7F) in (0, 8, 96):
        return "rtp", "RTP pt=%d (%dB)" % (p[1] & 0x7F, len(p))
    return None, None


def cmd_pcap_analyze(path):
    payloads = pcap_payloads(path)
    if not payloads:
        print("VERDICT|EMPTY|Пакетов не захвачено")
        return
    found, other = [], 0
    for p in payloads:
        t, d = detect(p)
        if t:
            found.append((t, d))
        else:
            other += 1
    print("INFO|Захвачено пакетов: %d" % len(payloads))
    seen = []
    for t, d in found:
        if t not in seen:
            seen.append(t)
            print("OK|" + d)
    if other:
        print("INFO|Прочих пакетов AWG: %d (не распознаются как WireGuard)" % other)
    if found:
        print("VERDICT|PASS|Цепочка мимикрии: %d пакет(ов) — %s" % (len(found), ", ".join(seen)))
    else:
        print("VERDICT|OK|Обфускация работает; пакеты мимикрии прошли до начала захвата")


# ════════════════════════ машинный API ════════════════════════
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _typed(val, typ):
    """Значение по типу ключа: s строка, n число, b да/нет, j JSON, f файл;
    L — список строк, R=колонки — список объектов (строки TSV): элементы через
    \\x1f (_kvl, _kvr) — без отдельного Python на список, как с py json-list."""
    if typ == "L":
        return [x for x in val.split(KV_SEP) if x]
    if typ.startswith("R="):
        return _rows([_split_key(c) for c in typ[2:].split(",")], val.split(KV_SEP))
    if typ == "n":
        try:
            return int(val)
        except ValueError:
            try:
                return float(val)
            except ValueError:
                return None
    if typ == "b":
        return val.strip().lower() in ("1", "true", "yes", "on", "y")
    if typ == "j":
        return json.loads(val) if val.strip() else None
    if typ == "f":
        try:
            return ANSI.sub("", read(val))
        except OSError:
            return ""
    return val


def _stdin_lines():
    """Строки stdin по \\n. splitlines() делил бы и по \\r, \\x1c-\\x1e, U+2028 —
    и свободный текст (комментарий, команда задачи) распадался на две строки."""
    return [l[:-1] if l.endswith("\r") else l for l in sys.stdin.read().split("\n")]


KV_SEP = "\x1f"             # разделитель элементов в значениях L и R= (json-kv)


def _split_key(key):
    name, _, typ = key.partition(":")
    return name, typ or "s"


def _rows(spec, lines):
    rows = []
    for line in lines:
        if not line:
            continue
        vals = line.split("\t")
        vals += [""] * (len(spec) - len(vals))
        rows.append({name: _typed(v, typ) for (name, typ), v in zip(spec, vals)})
    return rows


def cmd_json_kv():
    """Строки «ключ[:тип]<TAB>значение» → объект; точки в ключе — вложенность."""
    out = {}
    for line in _stdin_lines():
        if "\t" not in line:
            continue
        key, val = line.split("\t", 1)
        name, typ = _split_key(key)
        cur = out
        parts = name.split(".")
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
        cur[parts[-1]] = _typed(val, typ)
    print(json.dumps(out, ensure_ascii=False))


DNS_PROTO = {1: "DNSCrypt", 3: "DoT", 4: "DoQ", 5: "ODoH", 0x81: "релей DNSCrypt", 0x85: "релей ODoH"}


def _dns_stamps(path):
    """public-resolvers.md → {имя: [(протокол, адрес), ...]} по штампам sdns://."""
    out, name = {}, None
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read(8 << 20)
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            continue
        line = line.strip()
        if not (name and line.startswith("sdns://")):
            continue
        try:
            b = base64.urlsafe_b64decode(line[7:] + "=" * (-len(line[7:]) % 4))
        except ValueError:          # и binascii.Error
            continue
        if not b:
            continue
        addr = ""
        if b[0] in (1, 2, 3, 4) and len(b) > 9:
            addr = b[10:10 + b[9]].decode("ascii", "replace")
        out.setdefault(name, []).append((b[0], addr))
    return out


def cmd_dns_check(path, *names):
    """Имена резолверов, которые dnscrypt-proxy Тулзы (только DoH, только IPv4)
    отбросит, — с причиной и подсказкой. Код 1, если такие есть."""
    st = _dns_stamps(path)
    usable = sorted(n for n, v in st.items() if any(p == 2 and not a.startswith("[") for p, a in v))
    ok = set(usable)

    def alt(n, *cand):
        for c in cand:
            if c in ok:
                return c
        m = difflib.get_close_matches(n, usable, 1, 0.75)
        return m[0] if m else ""

    bad = []
    for n in names:
        if n in ok:
            continue
        v = st.get(n)
        if not v:
            a = alt(n, n + "-doh")
            bad.append("«%s» нет в списке public-resolvers%s" % (n, " — может, %s?" % a if a else ""))
        elif all(p != 2 for p, _ in v):
            a = alt(n, n + "-doh", n.replace("dnscrypt", "doh"))
            bad.append("«%s» — это %s, а шифрованный DNS Тулзы ходит только по DoH%s"
                       % (n, DNS_PROTO.get(v[0][0], "не DoH"), ": возьми %s" % a if a else ""))
        else:
            a = alt(n, n.replace("-ipv6", ""))
            bad.append("«%s» — только IPv6, а к резолверам сервер ходит по IPv4%s" % (n, ": возьми %s" % a if a else ""))
    if bad:
        print("\n".join(bad))
        sys.exit(1)


def cmd_json_rows(*cols):
    """Строки TSV → список объектов по колонкам «имя[:тип]»."""
    print(json.dumps(_rows([_split_key(c) for c in cols], _stdin_lines()), ensure_ascii=False))


def cmd_json_list():
    """Непустые строки stdin → JSON-массив строк."""
    print(json.dumps([l for l in _stdin_lines() if l], ensure_ascii=False))


def _peers_list(path):
    """peers.list туннеля → {ip: нода или ""}; None — файла нет."""
    try:
        text = read(path)
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        ip, _, node = line.strip().partition("|")
        if ip:
            out[ip] = node
    return out


def _first_ip(value):
    return value.split(",")[0].split("/")[0].strip()


def cmd_clients_json(conf, dump, client_dir, warp, xray, exits, db="", t2s=""):
    """Клиенты awg0 со статистикой `awg show dump`, туннелями и трафиком за
    месяц и по лимиту — для бота."""
    head, peers = split_peers(read(conf))
    entries = dict(entries_read(head)[0])
    stats = {}
    try:
        for line in read(dump).splitlines()[1:]:
            f = line.split("\t")
            if len(f) >= 7:
                stats[f[0]] = f
    except OSError:
        pass
    traffic = Traffic(db) if db else None
    if traffic:
        traffic.apply({k: (int(f[5]), int(f[6])) for k, f in stats.items() if f[5].isdigit() and f[6].isdigit()})
    today = time.strftime("%Y-%m-%d")
    now = int(time.time())
    tunnels = {"warp": _peers_list(warp), "xray": _peers_list(xray), "tun2socks": _peers_list(t2s), "exit": _peers_list(exits)}
    rows = []
    for b in peers:
        pub = peer_field(b, "PublicKey")
        if not pub:
            continue
        name = peer_name(b)
        orig = peer_meta(b, "orig_ips")
        ip = _first_ip(orig or peer_field(b, "AllowedIPs"))
        exp = meta_int(peer_meta(b, "expires"))
        s = stats.get(pub) or ["", "", "", "", "0", "0", "0"]
        hs = int(s[4]) if s[4].isdigit() else 0
        path = ""
        for suf in ("_awg3.conf", "_awg2.conf"):
            p = os.path.join(client_dir, name + suf)
            if name and os.path.isfile(p):
                path = p
                break
        row = {
            "name": name, "ip": ip, "pub": pub,
            "expires": exp if exp is not BAD else None, "blocked": bool(orig),
            "mimicry": peer_meta(b, "mimicry") or "none",
            "handshake": hs, "ago": now - hs if hs else None,
            "online": bool(hs) and now - hs < 180,
            "rx": int(s[5]) if s[5].isdigit() else 0, "tx": int(s[6]) if s[6].isdigit() else 0,
            "endpoint": "" if s[2] in ("", "(none)") else s[2], "file": path,
            # Перенесён из Amnezia: приватный ключ только у клиента — исходное имя
            "amnezia": peer_meta(b, "amnezia") or None,
            # Точка входа (каскад): None — напрямую или вход удалён
            "entry": peer_meta(b, "entry") if peer_meta(b, "entry") in entries else None,
        }
        limit, period = parse_limit(peer_meta(b, "limit"))
        by = peer_meta(b, "blocked_by")
        row.update(limit=limit or None, period=period or None,
                   blocked_by=(by or "expire") if orig else None,
                   speed=_mbit(peer_meta(b, "speed")) or None,
                   limit_slow=_mbit(peer_meta(b, "limit_slow")) or None,
                   # Заблокированный не «замедлен»: метку таймер держит до продления
                   slowed=peer_meta(b, "slowed_by") == "traffic" and not orig,
                   bad_meta=bad_meta(b),
                   used=traffic.used(pub, period) if traffic and limit else None,
                   month=traffic.raw_used(pub, "month") if traffic else None,
                   today=sum((traffic.d["days"].get(today) or {}).get(pub) or [0, 0]) if traffic else None)
        for t, lst in tunnels.items():
            if lst is None:
                row[t] = None
            elif t == "exit":
                row[t] = (lst[ip] or "shared") if ip in lst else "off"
            else:
                row[t] = ip in lst
        # Свой выход Xray клиента (пусто — выход по умолчанию)
        row["xray_out"] = (tunnels["xray"] or {}).get(ip) or ""
        rows.append(row)
    print(json.dumps(rows, ensure_ascii=False))


def _job_info(jdir, active):
    try:
        meta = json.loads(read(os.path.join(jdir, "meta.json")))
    except (OSError, ValueError):
        meta = {"id": os.path.basename(jdir)}
    try:
        res = json.loads(read(os.path.join(jdir, "result.json")))
    except (OSError, ValueError):
        res = None
    if res is not None:
        meta["state"] = "done"
        meta.update({k: res.get(k) for k in ("ok", "rc", "data", "error")})
        try:
            meta["finished"] = int(os.path.getmtime(os.path.join(jdir, "result.json")))
        except OSError:
            pass
    else:
        meta["state"] = "running" if active == "1" else "lost"
    return meta


def cmd_api_job_status(jdir, offset, active):
    """Состояние задачи и новый кусок журнала с байта offset. Кусок режется
    по концу строки: следующий опрос продолжит с целой строки."""
    info = _job_info(jdir, active)
    try:
        off = max(0, int(offset))
    except ValueError:
        off = 0
    try:
        with open(os.path.join(jdir, "log"), "rb") as f:
            f.seek(off)
            chunk = f.read(256 * 1024)
    except OSError:
        chunk = b""
    if info["state"] == "running":
        cut = chunk.rfind(b"\n") + 1
        chunk = chunk[:cut]
    info["offset"] = off + len(chunk)
    info["log"] = ANSI.sub("", chunk.decode("utf-8", "replace"))
    print(json.dumps(info, ensure_ascii=False))


def cmd_api_jobs(jobs_dir, *active_ids):
    """Последние 20 задач, новые сверху; active_ids — задачи с живым юнитом."""
    try:
        ids = sorted(os.listdir(jobs_dir), reverse=True)[:20]
    except OSError:
        ids = []
    rows = []
    for i in ids:
        info = _job_info(os.path.join(jobs_dir, i), "1" if i in active_ids else "0")
        info.pop("data", None)
        rows.append(info)
    print(json.dumps(rows, ensure_ascii=False))


# ── Дата-центры Cloudflare ────────────────────────────────
# colo из cdn-cgi/trace (FRA, AMS…) → город и страна: статус WARP по-человечески
# и выбор страны поиска узла по названию, городу или коду. Данные — списки
# speed.cloudflare.com/locations и cloudflarestatus.com (по сборке
# Netrvin/cloudflare-colo-list, MIT), декабрь 2026; названия стран — по-русски.
CF_COLOS = """
AAE DZ Annaba
ABJ CI Abidjan
ABQ US Albuquerque
ACC GH Accra
ACX CN Xingyi
ADB TR Izmir
ADD ET Addis Ababa
ADL AU Adelaide
AGR IN Agra
AIP IN Jalandhar
AKL NZ Auckland
AKX KZ Aktobe
ALA KZ Almaty
ALG DZ Algiers
AMD IN Ahmedabad
AMM JO Amman
AMS NL Amsterdam
ANC US Anchorage
ARI CL Arica
ARN SE Stockholm
ARU BR Aracatuba
ASK CI Yamoussoukro
ASU PY Asunción
ATH GR Athens
ATL US Atlanta
AUS US Austin
AVA CN Anshun
BAH BH Manama
BAQ CO Barranquilla
BBI IN Bhubaneswar
BCN ES Barcelona
BDQ IN Jamnagar
BEG RS Belgrade
BEL BR Belém
BEY LB Beirut
BGI BB Bridgetown
BGR US Bangor
BGW IQ Baghdad
BKK TH Bangkok
BLR IN Bangalore
BNA US Nashville
BNE AU Brisbane
BOD FR Bordeaux
BOG CO Bogotá
BOM IN Mumbai
BOS US Boston
BRU BE Brussels
BSB BR Brasilia
BSR IQ Basra
BTS SK Bratislava
BUD HU Budapest
BWN BN Bandar Seri Begawan
CAI EG Cairo
CAN CN Guangzhou
CAW BR Campos dos Goytacazes
CBR AU Canberra
CCU IN Kolkata
CDG FR Paris
CEB PH Cebu
CFC BR Cacador
CGB BR Cuiaba
CGD CN Changde
CGK ID Jakarta
CGO CN Zhengzhou
CGP BD Chittagong
CGY PH Cagayan de Oro
CHC NZ Christchurch
CJB IN Coimbatore
CKG CN Chongqing
CLE US Cleveland
CLO CO Cali
CLT US Charlotte
CMB LK Colombo
CMH US Columbus
CNF BR Belo Horizonte
CNN IN Kannur
CNX TH Chiang Mai
COK IN Kochi
COR AR Córdoba
CPH DK Copenhagen
CPT ZA Cape Town
CRK PH Tarlac City
CSX CN Changsha
CTU CN Chengdu
CVG US Cincinnati
CWB BR Curitiba
CZL DZ Constantine
CZX CN Changzhou
DAC BD Dhaka
DAD VN Da Nang
DAR TZ Dar es Salaam
DEL IN New Delhi
DEN US Denver
DFW US Dallas
DKR SN Dakar
DLA CM Douala
DLC CN Dalian
DME RU Moscow
DMM SA Dammam
DOH QA Doha
DPS ID Denpasar
DTW US Detroit
DUB IE Dublin
DUR ZA Durban
DUS DE Düsseldorf
DXB AE Dubai
DYU TJ Dushanbe
EBB UG Kampala
EBL IQ Erbil
EVN AM Yerevan
EWR US Newark
EZE AR Buenos Aires
FCO IT Rome
FIH CD Kinshasa
FLN BR Florianopolis
FOC CN Fuzhou
FOR BR Fortaleza
FRA DE Frankfurt
FRU KG Bishkek
FSD US Sioux Falls
FUK JP Fukuoka
FUO CN Foshan
GBE BW Gaborone
GDL MX Guadalajara
GEO GY Georgetown
GIG BR Rio de Janeiro
GND GD St. George's
GOT SE Gothenburg
GRU BR São Paulo
GUA GT Guatemala City
GUM GU Hagatna
GVA CH Geneva
GYD AZ Baku
GYE EC Guayaquil
GYN BR Goiania
HAK CN Chengmai
HAM DE Hamburg
HAN VN Hanoi
HBA AU Hobart
HEL FI Helsinki
HFA IL Haifa
HGH CN Shaoxing
HKG HK Hong Kong
HNL US Honolulu
HRE ZW Harare
HYD IN Hyderabad
HYN CN Taizhou
IAD US Ashburn
IAH US Houston
ICN KR Seoul
IND US Indianapolis
ISB PK Islamabad
IST TR Istanbul
ISU IQ Sulaymaniyah
IXC IN Chandigarh
JAI IN Jaipur
JAX US Jacksonville
JDO BR Juazeiro do Norte
JED SA Jeddah
JHB MY Johor Bahru
JIB DJ Djibouti
JNB ZA Johannesburg
JOG ID Yogyakarta
JOI BR Joinville
JRG IN Sambalpur
JXG CN Jiaxing
KBP UA Kyiv
KCH MY Kuching
KEF IS Reykjavík
KGL RW Kigali
KHH TW Kaohsiung City
KHI PK Karachi
KHN CN Nanchang
KIN JM Kingston
KIV MD Chișinău
KIX JP Osaka
KMG CN Kunming
KNU IN Kanpur
KTM NP Kathmandu
KUL MY Kuala Lumpur
KWE CN Guiyang
KWI KW Kuwait City
LAD AO Luanda
LAS US Las Vegas
LAX US Los Angeles
LCA CY Nicosia
LED RU Saint Petersburg
LHE PK Lahore
LHR GB London
LHW CN Lanzhou
LIM PE Lima
LIS PT Lisbon
LJU SI Ljubljana
LLK AZ Astara
LLW MW Lilongwe
LOS NG Lagos
LPB BO La Paz
LUH IN Ludhiana
LUN ZM Lusaka
LUX LU Luxembourg City
LYA CN Luoyang
LYS FR Lyon
MAA IN Chennai
MAD ES Madrid
MAN GB Manchester
MAO BR Manaus
MBA KE Mombasa
MCI US Kansas City
MCT OM Muscat
MDE CO Medellín
MEL AU Melbourne
MEM US Memphis
MEX MX Mexico City
MFM MO Macau
MIA US Miami
MLA MT Valletta
MLE MV Male
MLG ID Malang
MNL PH Manila
MPM MZ Maputo
MRS FR Marseille
MRU MU Port Louis
MSP US Minneapolis
MSQ BY Minsk
MUC DE Munich
MXP IT Milan
NAG IN Nagpur
NBO KE Nairobi
NJF IQ Najaf
NOU NC Noumea
NQN AR Neuquen
NQZ KZ Astana
NRT JP Tokyo
NVT BR Timbo
OKA JP Naha
OKC US Oklahoma City
OMA US Omaha
ORD US Chicago
ORF US Norfolk
ORN DZ Oran
OSL NO Oslo
OTP RO Bucharest
OUA BF Ouagadougou
PAT IN Patna
PBH BT Thimphu
PBM SR Paramaribo
PDX US Portland
PER AU Perth
PHL US Philadelphia
PHX US Phoenix
PIT US Pittsburgh
PKX CN Beijing
PMO IT Palermo
PMW BR Palmas
PNH KH Phnom Penh
PNQ IN Pune
POA BR Porto Alegre
POS TT Port of Spain
PPT PF Tahiti
PRG CZ Prague
PRN XK Prishtine
PTY PA Panama City
QRO MX Queretaro
QWJ BR Americana
RAO BR Ribeirao Preto
RDU US Durham
REC BR Recife
RIC US Richmond
RIX LV Riga
RUH SA Riyadh
RUN RE Saint-Denis
SAN US San Diego
SAP HN San Pedro Sula
SAT US San Antonio
SCL CL Santiago
SDQ DO Santo Domingo
SEA US Seattle
SFO US San Francisco
SGN VN Ho Chi Minh City
SHA CN Shanghai
SIN SG Singapore
SJC US San Jose
SJK BR São José dos Campos
SJO CR San José
SJP BR São José do Rio Preto
SJU PR San Juan
SJW CN Hengshui
SKG GR Thessaloniki
SKP MK Skopje
SLC US Salt Lake City
SMF US Sacramento
SOD BR Sorocaba
SOF BG Sofia
SSA BR Salvador
STI DO Santiago de los Caballeros
STL US St. Louis
STR DE Stuttgart
SUV FJ Suva
SYD AU Sydney
SZX CN Shenzhen
TAO CN Qingdao
TBS GE Tbilisi
TEN CN Tongren
TEZ IN Nagaon
TGU HN Tegucigalpa
TIA AL Tirana
TLH US Tallahassee
TLL EE Tallinn
TLV IL Tel Aviv
TNA CN Jinan
TNR MG Antananarivo
TPA US Tampa
TPE TW Taipei
TUN TN Tunis
TXL DE Berlin
TYN CN Yangquan
UDI BR Uberlandia
UDR IN Udaipur
UIO EC Quito
ULN MN Ulaanbaatar
URT TH Surat Thani
VCP BR Campinas
VIE AT Vienna
VIX BR Vitoria
VNO LT Vilnius
VTE LA Vientiane
WAW PL Warsaw
WDH NA Windhoek
WLG NZ Wellington
WRO PL Wroclaw
WUH CN Wuhan
XAP BR Chapeco
XFN CN Xiangyang
XIY CN Baoji
XNH IQ Nasiriyah
YHZ CA Halifax
YUL CA Montréal
YVR CA Vancouver
YWG CA Winnipeg
YXE CA Saskatoon
YYC CA Calgary
YYZ CA Toronto
ZAG HR Zagreb
ZDM PS Ramallah
ZRH CH Zurich
"""
CC_RU = """
AE ОАЭ
AL Албания
AM Армения
AO Ангола
AR Аргентина
AT Австрия
AU Австралия
AZ Азербайджан
BB Барбадос
BD Бангладеш
BE Бельгия
BF Буркина-Фасо
BG Болгария
BH Бахрейн
BN Бруней
BO Боливия
BR Бразилия
BT Бутан
BW Ботсвана
BY Беларусь
CA Канада
CD ДР Конго
CH Швейцария
CI Кот-д’Ивуар
CL Чили
CM Камерун
CN Китай
CO Колумбия
CR Коста-Рика
CY Кипр
CZ Чехия
DE Германия
DJ Джибути
DK Дания
DO Доминиканская Республика
DZ Алжир
EC Эквадор
EE Эстония
EG Египет
ES Испания
ET Эфиопия
FI Финляндия
FJ Фиджи
FR Франция
GB Великобритания
GD Гренада
GE Грузия
GH Гана
GR Греция
GT Гватемала
GU Гуам
GY Гайана
HK Гонконг
HN Гондурас
HR Хорватия
HU Венгрия
ID Индонезия
IE Ирландия
IL Израиль
IN Индия
IQ Ирак
IS Исландия
IT Италия
JM Ямайка
JO Иордания
JP Япония
KE Кения
KG Киргизия
KH Камбоджа
KR Южная Корея
KW Кувейт
KZ Казахстан
LA Лаос
LB Ливан
LK Шри-Ланка
LT Литва
LU Люксембург
LV Латвия
MD Молдова
MG Мадагаскар
MK Северная Македония
MN Монголия
MO Макао
MT Мальта
MU Маврикий
MV Мальдивы
MW Малави
MX Мексика
MY Малайзия
MZ Мозамбик
NA Намибия
NC Новая Каледония
NG Нигерия
NL Нидерланды
NO Норвегия
NP Непал
NZ Новая Зеландия
OM Оман
PA Панама
PE Перу
PF Французская Полинезия
PH Филиппины
PK Пакистан
PL Польша
PR Пуэрто-Рико
PS Палестинские территории
PT Португалия
PY Парагвай
QA Катар
RE Реюньон
RO Румыния
RS Сербия
RU Россия
RW Руанда
SA Саудовская Аравия
SE Швеция
SG Сингапур
SI Словения
SK Словакия
SN Сенегал
SR Суринам
TH Таиланд
TJ Таджикистан
TN Тунис
TR Турция
TT Тринидад и Тобаго
TW Тайвань
TZ Танзания
UA Украина
UG Уганда
US США
VN Вьетнам
XK Косово
ZA ЮАР
ZM Замбия
ZW Зимбабве
"""


def _colos():
    return [ln.split(" ", 2) for ln in CF_COLOS.strip().splitlines()]


def _cc_ru():
    return dict(ln.split(" ", 1) for ln in CC_RU.strip().splitlines())


def _fold(s):
    """Для поиска: регистр, ё/е и диакритика не важны (Düsseldorf = dusseldorf)."""
    s = unicodedata.normalize("NFKD", str(s).lower().replace("ё", "е"))
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def colo_countries():
    """Страны с дата-центрами: [{cc, name, cities}] по алфавиту русских названий."""
    ru, by = _cc_ru(), {}
    for _, cc, city in _colos():
        cities = by.setdefault(cc, [])
        if city not in cities:
            cities.append(city)
    return sorted(({"cc": cc, "name": ru.get(cc, cc), "cities": sorted(v)} for cc, v in by.items()),
                  key=lambda r: _fold(r["name"]))


def cmd_ws_countries():
    """Вывод warpscout scan -json (stdin) → коды стран узлов, где есть рабочие
    endpoint, по убыванию числа (поровну — в порядке вывода сканера). Страна — по коду узла (FRA → DE) из таблицы
    дата-центров, нет его там — node_country из двух букв. Узлы, которые DPI
    рвёт посреди сессии (torn-down и т. п.), не в счёт. Вход не JSON (старая
    сборка без -json) — выход 3: тогда о стране ничего не известно."""
    text = sys.stdin.read()
    # JSON сканера — вперемешку со строками хода («28/70»), одной строкой или
    # с переносами: берём каждый целый JSON-объект, где бы он ни начинался
    docs, dec, i = [], json.JSONDecoder(), 0
    while True:
        m = re.compile(r"[{\[]").search(text, i)
        if not m:
            break
        try:
            obj, end = dec.raw_decode(text, m.start())
        except ValueError:
            i = m.start() + 1
            continue
        if isinstance(obj, (dict, list)):
            docs.append(obj)
        i = end
    if not docs:
        sys.exit(3)
    colo_cc = {c[0]: c[1] for c in _colos()}
    count = {}

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        elif isinstance(x, dict):
            node = str(x.get("node") or x.get("colo") or "").upper()
            ncc = str(x.get("node_country") or x.get("country") or "").upper()
            cc = colo_cc.get(node) or (ncc if re.fullmatch(r"[A-Z]{2}", ncc) else "")
            if cc:
                count[cc] = count.get(cc, 0) + 1
            for k, v in x.items():
                if isinstance(v, (dict, list)) and not re.search(r"torn|drop|fail|error|reject", str(k), re.I):
                    walk(v)
    for d in docs:
        walk(d)
    order = list(count)
    for cc in sorted(count, key=lambda c: (-count[c], order.index(c))):
        print(cc)


def cmd_colo(code):
    """FRA → «Frankfurt<TAB>DE<TAB>Германия»; неизвестный код — пусто, код 1."""
    code = code.strip().upper()
    for c, cc, city in _colos():
        if c == code:
            print("%s\t%s\t%s" % (city, cc, _cc_ru().get(cc, cc)))
            return
    sys.exit(1)


_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                      "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


def colo_search(query, rows=None):
    """Страны по запросу. Две буквы, совпавшие с кодом, — только эта страна;
    иначе начало слова в названии или городе: «герм», «франкф» (кириллица
    транслитом — города латиницей), «dussel». Пусто — все."""
    rows = colo_countries() if rows is None else rows
    q = _fold(query).strip()
    if not q:
        return rows
    exact = [r for r in rows if r["cc"].lower() == q]
    if exact:
        return exact
    qs = {q, "".join(_TRANSLIT.get(ch, ch) for ch in q)}
    words = lambda t: re.split(r"[\s\-'.]+", _fold(t))
    return [r for r in rows if any(w.startswith(x) for x in qs for t in [r["name"], *r["cities"]] for w in words(t))]


def cmd_colo_find(*words):
    """Страны по запросу — «DE<TAB>Германия» построчно (меню awg2)."""
    if not " ".join(words).strip():
        return
    for r in colo_search(" ".join(words)):
        print("%s\t%s" % (r["cc"], r["name"]))


def cmd_colo_countries(*words):
    """Страны с дата-центрами (по запросу — найденные) в JSON: бот и панель."""
    print(json.dumps(colo_search(" ".join(words)), ensure_ascii=False))


def cmd_tg_targets(conf, admins_json):
    """Кому слать уведомления от таймеров: токен, прокси бота и ID
    владельцев (ADMIN_ID, у старых ботов ADMIN_CHAT_ID) и приглашённых
    админов — построчно. Пустой вывод — бот не настроен."""
    vals = {}
    try:
        for line in read(conf).splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and not k.startswith("#"):
                vals[k.strip().upper()] = v.strip().strip("\"'")
    except OSError:
        return
    ids = []
    for part in re.split(r"[,;\s]+", vals.get("ADMIN_ID") or vals.get("ADMIN_CHAT_ID", "")):
        if part.isdigit() and part not in ids:
            ids.append(part)
    try:
        for k in (json.loads(read(admins_json)).get("admins") or {}):
            if str(k).isdigit() and str(k) not in ids:
                ids.append(str(k))
    except (OSError, ValueError, AttributeError):
        pass
    token = vals.get("BOT_TOKEN", "")
    if token and ids:
        print("\n".join([token, vals.get("BOT_PROXY", "")] + ids))


def cmd_api_envelope(rc, data_file, log_file):
    print(json.dumps(_api_envelope(rc, data_file, log_file), ensure_ascii=False))


def cmd_trace_profile(path, t0, t1, rc):
    """Трассировка bash (PS4 «+ВРЕМЯ СТЕК_ФУНКЦИЙ|команда») → где время:
    функции — с вложенными, шаги — имя программы без аргументов."""
    ev = []
    try:
        with open(path, errors="replace") as f:
            for line in f:
                m = re.match(r"^\++(\d+\.\d+) ([^|]*)\|(.*)$", line.rstrip("\n"))
                if m:
                    ev.append((float(m.group(1)), m.group(2).split(), m.group(3)))
    except OSError:
        pass
    ev.sort(key=lambda e: e[0])
    end = float(t1)
    incl, steps = {}, {}
    for i, (t, stack, cmd) in enumerate(ev):
        d = ((ev[i + 1][0] if i + 1 < len(ev) else end) - t) * 1000
        for fn in set(stack):
            if fn not in ("main", "api_dispatch", "source"):
                incl[fn] = incl.get(fn, 0.0) + d
        word = (cmd.split() or [""])[0].strip("'\"")
        if not re.fullmatch(r"[\w.:-]{1,40}", word) or "=" in word:
            word = "…"
        key = (word, stack[0] if stack else "")
        steps[key] = steps.get(key, 0.0) + d
    funcs = sorted(incl.items(), key=lambda x: -x[1])[:14]
    top = sorted(steps.items(), key=lambda x: -x[1])[:10]
    print(json.dumps({"total": round((end - float(t0)) * 1000), "rc": int(rc), "n": len(ev),
                      "funcs": [{"fn": fn, "ms": round(ms)} for fn, ms in funcs],
                      "steps": [{"cmd": w, "fn": fn, "ms": round(ms)} for (w, fn), ms in top]}, ensure_ascii=False))


def cmd_api_data(data_file):
    """Данные команды из её файла — готовым JSON (в том числе отложенные, «#awg2-defer»)."""
    print(json.dumps(_api_envelope("0", data_file, os.devnull)["data"], ensure_ascii=False))


def cmd_api_batch_env(*triples):
    """Ответы команд пакета (код, файл данных, файл журнала)... → список."""
    print(json.dumps([_api_envelope(*triples[i:i + 3]) for i in range(0, len(triples) - 2, 3)], ensure_ascii=False))


_DEFER = "#awg2-defer\t"
_DEFER_FN = {"json-kv": "cmd_json_kv", "json-rows": "cmd_json_rows", "json-list": "cmd_json_list",
             "batch-env": "cmd_api_batch_env"}


def _deferred(raw):
    """«#awg2-defer<TAB>преобразователь<TAB>аргументы…» и строки → данные: JSON
    собирается здесь, тем же запуском, что и ответ (api_obj, api_rows, api_list)."""
    head, _, body = raw.partition("\n")
    parts = head.split("\t")[1:]
    fn = globals().get(_DEFER_FN.get(parts[0] if parts else "", ""))
    if fn is None:
        return None
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(body), io.StringIO()
    try:
        fn(*parts[1:])
        out = sys.stdout.getvalue()
    finally:
        sys.stdin, sys.stdout = old_in, old_out
    return json.loads(out)


def _api_envelope(rc, data_file, log_file):
    try:
        raw = read(data_file)
    except OSError:
        raw = ""
    try:
        data = _deferred(raw) if raw.startswith(_DEFER) else (json.loads(raw.strip()) if raw.strip() else None)
    except ValueError:
        data = None
    try:
        log = ANSI.sub("", read(log_file))
    except OSError:
        log = ""
    log = "\n".join(line.rstrip() for line in log.splitlines()).strip("\n")
    error = ""
    if rc != "0":
        errs = [l.strip()[1:].strip() for l in log.splitlines() if l.strip().startswith("×")]
        error = errs[-1] if errs else (log.splitlines()[-1].strip() if log else "код %s" % rc)
    return {"ok": rc == "0", "rc": int(rc), "data": data, "log": log, "error": error}


# ════════════════════════ архивы ════════════════════════
# ── Готовые сертификаты сервера ───────────────────────────
# Сертификаты, которые уже выпустили другие программы (Caddy, certbot,
# acme.sh, Marzban, 3x-ui, nginx), — Mini App может взять их, не трогая
# порт 80: продлевает их тот, кто выпустил. Подходит только публичный
# сертификат (не самоподписанный), с ключом от него, не истекающий в
# ближайшие сутки и выписанный на этот сервер — IP сервера или домен,
# который ведёт на него.
CERT_GLOBS = (
    ("Caddy", "var/lib/caddy/.local/share/caddy/certificates/*/*/*.crt", "{dir}/{stem}.key"),
    ("Caddy", "root/.local/share/caddy/certificates/*/*/*.crt", "{dir}/{stem}.key"),
    ("Caddy", "home/*/.local/share/caddy/certificates/*/*/*.crt", "{dir}/{stem}.key"),
    ("Caddy", "var/lib/docker/volumes/*/_data/caddy/certificates/*/*/*.crt", "{dir}/{stem}.key"),
    ("Caddy", "var/lib/docker/volumes/*/_data/certificates/*/*/*.crt", "{dir}/{stem}.key"),
    ("certbot", "etc/letsencrypt/live/*/fullchain.pem", "{dir}/privkey.pem"),
    ("acme.sh", "root/.acme.sh/*/fullchain.cer", "{dir}/{dirname}.key"),
    ("Marzban", "var/lib/marzban/certs/*/fullchain.pem", "{dir}/key.pem"),
    ("Marzban", "var/lib/marzban/certs/fullchain.pem", "{dir}/key.pem"),
    ("3x-ui", "root/cert/*/fullchain.pem", "{dir}/privkey.pem"),
    ("3x-ui", "root/cert/fullchain.pem", "{dir}/privkey.pem"),
)
NGINX_GLOBS = ("etc/nginx/nginx.conf", "etc/nginx/conf.d/*.conf", "etc/nginx/sites-enabled/*")


def _openssl(*args, data=None):
    import subprocess
    try:
        r = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _cert_candidates(root):
    import glob
    seen = set()
    for source, pat, key_tpl in CERT_GLOBS:
        for crt in sorted(glob.glob(os.path.join(root, pat))):
            d = os.path.dirname(crt)
            stem = os.path.basename(crt).rsplit(".", 1)[0]
            dirname = os.path.basename(d).removesuffix("_ecc")
            key = key_tpl.format(dir=d, stem=stem, dirname=dirname)
            if (crt, key) not in seen:
                seen.add((crt, key))
                yield source, crt, key
    # nginx: пары ssl_certificate / ssl_certificate_key в порядке появления
    for pat in NGINX_GLOBS:
        for conf in sorted(glob.glob(os.path.join(root, pat))):
            try:
                text = read(conf)
            except (OSError, UnicodeDecodeError):
                continue
            crt = None
            for m in re.finditer(r"^\s*(ssl_certificate(?:_key)?)\s+([^;\s]+)\s*;", text, re.M):
                path = m[2].strip("'\"")
                if not path.startswith("/") or "$" in path:
                    continue
                path = os.path.join(root, path.lstrip("/"))
                if m[1] == "ssl_certificate":
                    crt = path
                elif crt and (crt, path) not in seen:
                    seen.add((crt, path))
                    yield "nginx", crt, path
                    crt = None


def _cert_info(crt, key):
    """{names, ips, expires} публичного сертификата с подходящим ключом; иначе None."""
    try:
        if not (os.path.isfile(crt) and os.path.isfile(key)) or os.path.getsize(crt) > 1 << 20:
            return None
    except OSError:
        return None
    out = _openssl("x509", "-in", crt, "-noout", "-enddate", "-subject", "-issuer", "-ext", "subjectAltName",
                   "-nameopt", "RFC2253")
    if out is None:
        return None
    text = out.decode("utf-8", "replace")
    sub = re.search(r"^subject=(.*)$", text, re.M)
    iss = re.search(r"^issuer=(.*)$", text, re.M)
    if not sub or not iss or sub[1].strip() == iss[1].strip():
        return None                               # самоподписанный — Telegram не примет
    end = re.search(r"^notAfter=(.*)$", text, re.M)
    if not end:
        return None
    # «Dec  3 12:00:00 2026 GMT» — месяц по-английски при любой локали сервера
    m = re.match(r"([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(\d{4})", end[1].strip())
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    if not m or m[1] not in months:
        return None
    import calendar
    expires = calendar.timegm((int(m[6]), months.index(m[1]) + 1, int(m[2]), int(m[3]), int(m[4]), int(m[5]), 0, 0, 0))
    if expires < time.time() + 86400:
        return None
    pub_c = _openssl("x509", "-in", crt, "-noout", "-pubkey")
    pub_k = _openssl("pkey", "-in", key, "-pubout")
    if not pub_c or not pub_k or pub_c.strip() != pub_k.strip():
        return None                               # ключ не от этого сертификата
    names = re.findall(r"DNS:([^,\s]+)", text)
    ips = re.findall(r"IP Address:([0-9.]+)", text)
    return {"names": [n.lower() for n in names if not n.startswith("*.")], "ips": ips, "expires": expires}


def _resolves_to(name, ip):
    import socket
    try:
        return ip in {a[4][0] for a in socket.getaddrinfo(name, None, socket.AF_INET)}
    except (OSError, UnicodeError):
        return False


def cmd_cert_find(pub_ip, root="/", *exclude):
    """Готовые сертификаты для Mini App: строки «имя<TAB>источник<TAB>сертификат
    <TAB>ключ<TAB>до (unix)», свежие сверху; одно имя — один, самый долгий."""
    skip = tuple(os.path.realpath(e) for e in exclude if e)
    best = {}
    for source, crt, key in _cert_candidates(root):
        if skip and os.path.realpath(crt).startswith(skip):
            continue
        info = _cert_info(crt, key)
        if not info:
            continue
        name = pub_ip if pub_ip in info["ips"] else next(
            (n for n in info["names"] if _resolves_to(n, pub_ip)), "")
        if name and (name not in best or info["expires"] > best[name][4]):
            best[name] = (name, source, crt, key, info["expires"])
    for row in sorted(best.values(), key=lambda r: -r[4]):
        print("\t".join(map(str, row)))


# ── Список изменений ──────────────────────────────────────
CL_HEAD = re.compile(r"^##\s+(v\d+(?:\.\d+){1,3})\b\s*(.*)$")


def _ver_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


# Модуль ядра: смена API udp_tunnel (struct socket → struct sock) пришла в
# 7.1.5, и апстрим выбирает вызов по номеру версии. Ядра дистрибутивов
# переносят её в старые версии частично: в Ubuntu 7.0.0-38 setup_udp_tunnel_sock
# уже берёт struct sock, а udp_tunnel_sock_release — ещё struct socket, и
# модуль не собирается. Для ядер < 7.1.5 вызов выбирается по заголовкам.
MOD_UDP_OLD = """#if LINUX_VERSION_CODE < KERNEL_VERSION(7, 1, 5)
#include <net/udp_tunnel.h>
#define setup_udp_tunnel_sock(net, sk, sock_cfg) setup_udp_tunnel_sock(net, sk->sk_socket, sock_cfg)
#define udp_tunnel_sock_release(sk) udp_tunnel_sock_release(sk->sk_socket)
#endif"""
MOD_UDP_NEW = """#if LINUX_VERSION_CODE < KERNEL_VERSION(7, 1, 5)
#include <net/udp_tunnel.h>
/* awg2: перенос смены API в старые ядра — по заголовкам (compat/Kbuild.include) */
#ifndef COMPAT_UDP_TUNNEL_SETUP_SK
#define setup_udp_tunnel_sock(net, sk, sock_cfg) setup_udp_tunnel_sock(net, sk->sk_socket, sock_cfg)
#endif
#ifndef COMPAT_UDP_TUNNEL_RELEASE_SK
#define udp_tunnel_sock_release(sk) udp_tunnel_sock_release(sk->sk_socket)
#endif
#endif"""
MOD_UDP_KBUILD = """
# awg2: смена API udp_tunnel, перенесённая в ядро дистрибутива до 7.1.5.
# Без запятых и скобок в шаблоне — для ifneq они разделители («.» — любой символ)
ifneq ($(shell grep -s "setup_udp_tunnel_sock.struct net .net. struct sock .sk" "$(srctree)/include/net/udp_tunnel.h"),)
ccflags-y += -DCOMPAT_UDP_TUNNEL_SETUP_SK
endif
ifneq ($(shell grep -s "udp_tunnel_sock_release.struct sock ." "$(srctree)/include/net/udp_tunnel.h"),)
ccflags-y += -DCOMPAT_UDP_TUNNEL_RELEASE_SK
endif
"""


def cmd_mod_compat_patch(src):
    """Правка исходников модуля перед сборкой (каталог src тега). Печатает
    patched | already | skip — skip, если в теге этого места нет (апстрим
    поправил сам или переписал): тогда исходник не трогаем."""
    compat, kbuild = os.path.join(src, "compat/compat.h"), os.path.join(src, "compat/Kbuild.include")
    if not (os.path.isfile(compat) and os.path.isfile(kbuild)):
        print("skip")
        return
    text = read(compat)
    if "COMPAT_UDP_TUNNEL_SETUP_SK" in text:
        print("already")
        return
    if MOD_UDP_OLD not in text:
        print("skip")
        return
    with open(compat, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write(text.replace(MOD_UDP_OLD, MOD_UDP_NEW, 1))
    with open(kbuild, "a", encoding="utf-8") as f:
        f.write(MOD_UDP_KBUILD)
    print("patched")


def cmd_changelog_json(current, available=None):
    """CHANGELOG.md из stdin → разделы для экрана «Обновление»: новее
    установленной версии (сверху самая новая, не больше десяти), а если
    новее нет — раздел текущей. Заголовок раздела: «## v1.1.1 — дата (бот 3.1.0)».
    available — версия к обновлению по свежему кэшу проверки (пусто — новее нет)."""
    sections, cur = [], None
    for line in sys.stdin.read().replace("\r", "").split("\n"):
        m = CL_HEAD.match(line)
        if m:
            cur = {"version": m[1], "title": m[2].strip(" —–-"), "lines": []}
            sections.append(cur)
        elif line.startswith("## "):
            cur = None
        elif cur is not None:
            cur["lines"].append(line)
    for s in sections:
        body = "\n".join(s.pop("lines")).strip()
        s["body"] = re.sub(r"(?:\n\s*-{3,}\s*)+$", "", body).strip()[:20000]
    now = _ver_tuple(current)
    newer = sorted((s for s in sections if _ver_tuple(s["version"]) > now),
                   key=lambda s: _ver_tuple(s["version"]), reverse=True)[:10]
    shown = newer or [s for s in sections if _ver_tuple(s["version"]) == now][:1]
    out = {"current": current, "newer": bool(newer), "sections": shown}
    if available is not None:
        out["available"] = available
    print(json.dumps(out, ensure_ascii=False))


def cmd_safe_untar(archive, dest):
    """Распаковать только обычные файлы и каталоги без выхода за dest:
    архив может прийти от пользователя (бэкап, загруженный в бота)."""
    import tarfile
    root = os.path.realpath(dest)
    os.makedirs(root, exist_ok=True)
    n = 0
    try:
        tar = tarfile.open(archive, "r:*")
    except (tarfile.TarError, OSError):
        die("это не архив tar.gz")
    with tar:
        for m in tar.getmembers():
            parts = [p for p in m.name.replace("\\", "/").split("/") if p not in ("", ".")]
            if not parts or ".." in parts or not (m.isfile() or m.isdir()):
                continue
            path = os.path.join(root, *parts)
            if m.isdir():
                os.makedirs(path, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            src = tar.extractfile(m)
            with open(path, "wb") as f:
                shutil.copyfileobj(src, f)
            os.chmod(path, 0o600)
            n += 1
    if not n:
        die("в архиве нет файлов")


def cmd_web_hash():
    """Пароль веб-панели (stdin) → scrypt-хеш в формате awgbot.web.hash_password."""
    import base64
    import hashlib
    pw = sys.stdin.read()
    if not pw:
        die("пустой пароль")
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    print("scrypt$%d$%d$%d$%s$%s" % (2 ** 14, 8, 1, base64.b64encode(salt).decode(), base64.b64encode(dk).decode()))


# ── Перенос из Amnezia (Docker) ──
# Файлы из контейнера Amnezia — недоверенные данные: контейнер мог быть
# изменён, а его конфиг пойдёт в awg-quick под root. Берём только известные
# ключи с проверенными значениями; команды (PostUp, PreUp…) и всё прочее
# отбрасываются, о каждом пропуске — предупреждение.
AMN_RANGE = r"[0-9]{1,10}(?:-[0-9]{1,10})?"
AMN_KEYS = (
    ("Jc", r"[0-9]{1,3}"), ("Jmin", r"[0-9]{1,4}"), ("Jmax", r"[0-9]{1,4}"),
    ("S1", r"[0-9]{1,4}"), ("S2", r"[0-9]{1,4}"), ("S3", r"[0-9]{1,4}"), ("S4", r"[0-9]{1,2}"),
    ("H1", AMN_RANGE), ("H2", AMN_RANGE), ("H3", AMN_RANGE), ("H4", AMN_RANGE),
    ("HeaderProtectionKey", "key"), ("ContentPaddingAddition", AMN_RANGE),
    ("RekeyAfterTime", AMN_RANGE), ("RekeyTimeout", AMN_RANGE), ("RejectAfterTime", AMN_RANGE),
    ("KeepaliveTimeout", AMN_RANGE), ("MaxHandshakeAttempts", AMN_RANGE),
    ("RandomTrailers", r"(?:on|off|true|false|0|1)"), ("DisableCookies", r"(?:on|off|true|false|0|1)"),
)
AMN_MTU = 1376              # как у клиентов Amnezia: новые клиенты Тулзы получат тот же MTU
AMN_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяєіїґ", (
    "a b v g d e e zh z i y k l m n o p r s t u f kh ts ch sh sch - y - e yu ya e i yi g").split()))


def cmd_gh_digest(asset):
    """Ответ API GitHub о релизе (stdin) → «тег sha256» файла asset; нет суммы — пусто."""
    try:
        rel = json.loads(sys.stdin.read())
        tag = rel["tag_name"]
        dig = next(a.get("digest") for a in rel["assets"] if a.get("name") == asset)
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return
    m = re.fullmatch(r"sha256:([0-9a-f]{64})", dig or "")
    if m and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", str(tag)):
        print(tag, m.group(1))


def _b64key(v):
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}=", v or ""):
        return False
    try:
        return len(base64.b64decode(v, validate=True)) == 32
    except ValueError:
        return False


def _amn_value(key, rx, v):
    if rx == "key":
        return _b64key(v)
    if not re.fullmatch(rx, v, re.I):
        return False
    # Диапазоны и числа — в uint32, «от» не больше «до»
    nums = [int(x) for x in re.findall(r"[0-9]+", v)]
    return all(n <= 0xFFFFFFFF for n in nums) and (len(nums) < 2 or nums[0] <= nums[1])


def _amn_parse_conf(text):
    """→ (interface {ключ: значение}, [peer {ключ: значение}], [непереносимые ключи])."""
    iface, peers, cur, extra = {}, [], None, []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        sec = re.fullmatch(r"\[\s*(\w+)\s*\]", line)
        if sec:
            name = sec.group(1).lower()
            if name == "interface":
                cur = iface
            elif name == "peer":
                cur = {}
                peers.append(cur)
            else:
                cur = None
                extra.append("[%s]" % sec.group(1)[:20])
            continue
        m = re.fullmatch(r"([A-Za-z0-9]{1,40})\s*=\s*(.*?)", line)
        if not m or cur is None:
            extra.append(line[:20])
            continue
        k = m.group(1)
        if k in cur:
            extra.append(k)          # повтор ключа: берём первое значение
            continue
        cur[k] = m.group(2)
    return iface, peers, extra


def _amn_names(table_text):
    """clientsTable → {публичный ключ: имя}."""
    out = {}
    try:
        data = json.loads(table_text) if table_text.strip() else []
    except ValueError:
        return out, ["таблица клиентов не JSON — имена не перенесены"]
    if not isinstance(data, list):
        return out, ["таблица клиентов не список — имена не перенесены"]
    for row in data[:5000]:
        if not isinstance(row, dict):
            continue
        pub, ud = row.get("clientId"), row.get("userData")
        name = ud.get("clientName") if isinstance(ud, dict) else None
        if isinstance(pub, str) and _b64key(pub) and isinstance(name, str):
            out.setdefault(pub, name)
    return out, []


def _amn_label(orig):
    """Исходное имя для метки: без управляющих символов, переводов строк и «=»."""
    s = "".join(ch for ch in orig if ch.isprintable() and ch not in "\r\n=")
    return re.sub(r"\s+", " ", s).strip()[:64]


def _amn_slug(orig):
    out = []
    for ch in orig:
        t = AMN_TRANSLIT.get(ch.lower())
        if t is None:
            out.append(ch)
        elif t != "-":
            out.append(t.capitalize() if ch.isupper() else t)
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", "".join(out)).strip("_-")
    return re.sub(r"_+", "_", s)[:32].strip("_-")


def amnezia_model(conf_text, table_text, host_port=""):
    """Проверенная модель сервера Amnezia: {iface, peers, ...}, ошибки, предупреждения."""
    import ipaddress
    errors, warns = [], []
    iface, peers, extra = _amn_parse_conf(conf_text)
    if extra:
        warns.append("не переносится: " + ", ".join(sorted(set(extra)))[:300])
    priv = iface.get("PrivateKey", "")
    if not _b64key(priv):
        errors.append("нет ключа сервера (PrivateKey) или он повреждён")
    port = iface.get("ListenPort", "")
    if not (re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535):
        errors.append("порт сервера (ListenPort) не задан или неверный")
        port = ""
    if re.fullmatch(r"[0-9]{1,5}", host_port or "") and 1 <= int(host_port) <= 65535 and host_port != port:
        warns.append("порт контейнера %s проброшен наружу как %s — сервер будет слушать %s" % (port, host_port, host_port))
        port = host_port
    net = addr = None
    for a in [x.strip() for x in iface.get("Address", "").split(",") if x.strip()]:
        try:
            itf = ipaddress.ip_interface(a)
        except ValueError:
            continue
        if itf.version == 4 and 16 <= itf.network.prefixlen <= 30 and itf.network.is_private:
            net, addr = itf.network, a
            break
        warns.append("адрес %s не переносится" % a[:45])
    if net is None:
        errors.append("нет адреса сервера IPv4 в частной подсети (/16–/30)")
    params, mtu = [], AMN_MTU
    for k, rx in AMN_KEYS:
        if k in iface:
            v = iface[k].strip()
            if _amn_value(k, rx, v):
                params.append((k, v))
            else:
                errors.append("параметр %s: неверное значение" % k)
    m = iface.get("MTU", "")
    if m:
        if re.fullmatch(r"[0-9]{3,4}", m) and 576 <= int(m) <= 9000:
            mtu = int(m)
        else:
            warns.append("MTU сервера неверный — будет %d" % AMN_MTU)
    known = {"PrivateKey", "ListenPort", "Address", "MTU"} | {k for k, _ in AMN_KEYS}
    dropped = sorted(k for k in iface if k not in known)
    if dropped:
        warns.append("не переносится из [Interface]: " + ", ".join(dropped)[:200])
    keys = dict(params)
    if "RandomTrailers" in keys or "DisableCookies" in keys:
        proto = "3.1"
    elif "HeaderProtectionKey" in keys:
        proto = "3.0"
    else:
        proto = "2.0"
    names, w = _amn_names(table_text)
    warns += w
    out, seen_pub, seen_ip, used = [], set(), set(), set()
    for i, p in enumerate(peers):
        pub, psk = p.get("PublicKey", ""), p.get("PresharedKey", "")
        if not _b64key(pub) or pub in seen_pub:
            warns.append("пир %d пропущен: нет ключа, ключ повреждён или повторяется" % (i + 1))
            continue
        if psk and not _b64key(psk):
            warns.append("пир %d пропущен: PresharedKey повреждён" % (i + 1))
            continue
        ips = []
        for a in [x.strip() for x in p.get("AllowedIPs", "").split(",") if x.strip()]:
            try:
                n = ipaddress.ip_network(a, strict=True)
            except ValueError:
                n = None
            if n is not None and n.version == 4 and n.prefixlen == 32 and net is not None \
                    and n.network_address in net and str(n) not in seen_ip \
                    and str(n.network_address) != str(addr).split("/")[0]:
                ips.append(str(n))
        if not ips:
            warns.append("пир %d пропущен: нет своего адреса /32 в подсети сервера" % (i + 1))
            continue
        seen_pub.add(pub)
        seen_ip.update(ips)
        orig = _amn_label(names.get(pub, ""))
        name = _amn_slug(orig) or "amnezia_" + ips[0].split("/")[0].rsplit(".", 1)[1]
        base, n = name, 2
        while name.lower() in used:
            sfx = "_%d" % n
            name, n = base[:32 - len(sfx)] + sfx, n + 1
        used.add(name.lower())
        out.append({"name": name, "orig": orig, "ip": ips[0].split("/")[0], "pub": pub, "psk": psk,
                    "allowed": ", ".join(ips)})
    if not out and not errors:
        warns.append("клиентов не найдено — перенесётся пустой сервер")
    model = {"proto": proto, "port": int(port) if port else 0, "net": str(net) if net else "",
             "address": addr or "", "mtu": mtu, "params": params, "priv": priv, "peers": out}
    return model, errors, warns


def _amn_load(dir_):
    conf = ""
    for n in ("awg0.conf", "wg0.conf"):
        f = os.path.join(dir_, n)
        if os.path.isfile(f):
            conf = read(f)
            break
    table = os.path.join(dir_, "clientsTable")
    port = os.path.join(dir_, "host_port")
    return amnezia_model(conf, read(table) if os.path.isfile(table) else "",
                         read(port).strip() if os.path.isfile(port) else "")


def cmd_amnezia_scan(dir_, container="", running="0", blockers="", notes=""):
    """Сводка для меню, бота и панели — без ключей. blockers — что мешает
    переносу (server, components, proto) — считает awg2; notes=dns — рядом
    работает контейнер AmneziaDNS."""
    m, errors, warns = _amn_load(dir_)
    if notes == "dns":
        warns.append("рядом работает AmneziaDNS (amnezia-dns) — переносом не трогается; клиенты с DNS 172.29.172.254 "
                     "ходят через него и дальше, пока контейнер работает")
    print(json.dumps({"container": container, "running": running == "1", "migrated": False,
                      "proto": m["proto"], "port": m["port"], "net": m["net"], "address": m["address"],
                      "mtu": m["mtu"], "clients": [{"name": p["name"], "orig": p["orig"], "ip": p["ip"]}
                                                    for p in m["peers"]],
                      "errors": errors, "warnings": warns,
                      "blockers": [b for b in blockers.split(",") if b]}, ensure_ascii=False))


AMN_BLOCK = {"server": "сервер Тулзы уже создан — перенос только на сервер без своего awg0",
             "components": "сначала установи компоненты (Сервер → Установить компоненты)",
             "proto": "модуль ядра не умеет эту версию AWG — обнови модуль"}


def cmd_amnezia_show():
    """Сводка amnezia-scan (stdin) — текстом для меню awg2."""
    d = json.loads(sys.stdin.read() or "{}")
    print("  Контейнер : %s (%s)" % (d.get("container") or "—", "работает" if d.get("running") else "остановлен"))
    print("  AWG %s, порт %s/udp, подсеть %s, клиентов: %d" % (d.get("proto"), d.get("port"), d.get("net"),
                                                              len(d.get("clients") or [])))
    for c in (d.get("clients") or [])[:60]:
        orig = c.get("orig") or ""
        print("    %-15s %s%s" % (c.get("ip"), c.get("name"), "  ← " + orig if orig and orig != c.get("name") else ""))
    for w in d.get("warnings") or []:
        print("  ⚠ " + w)
    for e in d.get("errors") or []:
        print("  ✖ " + e)
    for b in d.get("blockers") or []:
        print("  ✖ " + AMN_BLOCK.get(b, b))
    if d.get("errors") or d.get("blockers"):
        sys.exit(1)                 # переносить нельзя — меню не спрашивает «yes»
    print("  Конфиги клиентов останутся прежними. Приватных ключей клиентов на сервере нет —")
    print("  для перенесённых Тулза не покажет конфиг и QR, а перевыпустит их по просьбе.")


def cmd_amnezia_conf(dir_, part):
    """Конфиг сервера Тулзы: part=iface — шапка и [Interface], peers — клиенты."""
    m, errors, _ = _amn_load(dir_)
    if errors:
        die("; ".join(errors))
    if part == "iface":
        print("# AWG_PROFILE=lite")
        print("# AmneziaWG Toolza — AWG %s server config (перенесён из Amnezia)" % m["proto"])
        print("# Region: world")
        print("# AWG_PROTO=%s" % m["proto"])
        print("# AWG_OBF_LEVEL=1")
        print("# AWG_MIMICRY=none")
        print("# AWG_IMPORTED=amnezia")
        print("[Interface]")
        print("PrivateKey = %s" % m["priv"])
        print("Address = %s" % m["address"])
        print("ListenPort = %d" % m["port"])
        print("MTU = %d" % m["mtu"])
        for k, v in m["params"]:
            print("%s = %s" % (k, v))
    elif part == "peers":
        for p in m["peers"]:
            print("\n[Peer]\n# %s" % p["name"])
            if p["orig"] and p["orig"] != p["name"]:
                print("# amnezia=%s" % p["orig"])
            else:
                print("# amnezia=%s" % p["name"])
            print("PublicKey = %s" % p["pub"])
            if p["psk"]:
                print("PresharedKey = %s" % p["psk"])
            print("AllowedIPs = %s" % p["allowed"])
    elif part == "net":
        print(m["net"])
    else:
        die("часть: iface|peers|net")


COMMANDS = {
    "peers": cmd_peers, "meta-set": cmd_meta_set, "peer-del": cmd_peer_del,
    "peer-rename": cmd_peer_rename, "peer-rekey": cmd_peer_rekey, "meta-get": cmd_meta_get, "traffic-rekey": cmd_traffic_rekey, "peers-clear": cmd_peers_clear,
    "params-replace": cmd_params_replace, "keepalive-set": cmd_keepalive_set, "params-check": cmd_params_check,
    "i-replace": cmd_i_replace,
    "amnezia-scan": cmd_amnezia_scan, "amnezia-conf": cmd_amnezia_conf, "amnezia-show": cmd_amnezia_show,
    "expire-set": cmd_expire_set, "expire-clear": cmd_expire_clear, "meta-check": cmd_meta_check,
    "gh-digest": cmd_gh_digest, "expire-check": cmd_expire_check, "free-ip": cmd_free_ip,
    "traffic-save": cmd_traffic_save, "traffic-merge": cmd_traffic_merge,
    "traffic-tick": cmd_traffic_tick, "traffic-daily": cmd_traffic_daily, "traffic-now": cmd_traffic_now,
    "traffic-rows": cmd_traffic_rows, "traffic-report": cmd_traffic_report,
    "limit-set": cmd_limit_set, "limit-reset": cmd_limit_reset, "size-parse": cmd_size_parse,
    "speed-plan": cmd_speed_plan,
    "web-hash": cmd_web_hash,
    "net-of": cmd_net_of, "pick-net": cmd_pick_net, "net-overlaps": cmd_net_overlaps,
    "allowed-except": cmd_allowed_except,
    "rand-key": cmd_rand_key, "phobos-link": cmd_phobos_link, "exit-conf-fix": cmd_exit_conf_fix,
    "warp-merge": cmd_warp_merge, "ws-junk": cmd_ws_junk,
    "conf-hooks": cmd_conf_hooks, "mod-compat-patch": cmd_mod_compat_patch,
    "xray-link": cmd_xray_link, "xray-default": cmd_xray_default, "xray-add": cmd_xray_add,
    "xray-del": cmd_xray_del, "xray-tags": cmd_xray_tags, "xray-outs": cmd_xray_outs, "xray-facts": cmd_xray_facts, "xray-restore-clean": cmd_xray_restore_clean, "xray-probe": cmd_xray_probe,
    "xray-probe-tag": cmd_xray_probe_tag, "xray-tun-probe": cmd_xray_tun_probe, "xray-compat": cmd_xray_compat,
    "xray-test-copy": cmd_xray_test_copy,
    "xray-balancer": cmd_xray_balancer, "xray-balancer-get": cmd_xray_balancer_get,
    "xray-observatory-get": cmd_xray_observatory_get, "xray-observatory-set": cmd_xray_observatory_set,
    "xray-main": cmd_xray_main, "xray-main-get": cmd_xray_main_get,
    "xray-ru": cmd_xray_ru, "xray-prepare": cmd_xray_prepare,
    "xray-sub-parse": cmd_xray_sub_parse, "xray-sub-meta": cmd_xray_sub_meta, "xray-sub-probe": cmd_xray_sub_probe,
    "xray-sub-hash": cmd_xray_sub_hash, "xray-sub-drop": cmd_xray_sub_drop, "xray-sub-apply": cmd_xray_sub_apply,
    "xray-check-conf": cmd_xray_check_conf, "xray-check-run": cmd_xray_check_run, "xray-sub-skip": cmd_xray_sub_skip,
    "pcap-analyze": cmd_pcap_analyze, "safe-untar": cmd_safe_untar,
    "cert-find": cmd_cert_find, "changelog-json": cmd_changelog_json,
    "entry": cmd_entry, "json-kv": cmd_json_kv, "json-rows": cmd_json_rows, "dns-check": cmd_dns_check, "json-list": cmd_json_list,
    "clients-json": cmd_clients_json, "api-envelope": cmd_api_envelope,
    "api-job-status": cmd_api_job_status, "api-jobs": cmd_api_jobs,
    "tg-targets": cmd_tg_targets,
    "api-batch-env": cmd_api_batch_env, "api-data": cmd_api_data, "trace-profile": cmd_trace_profile, "colo": cmd_colo, "ws-countries": cmd_ws_countries, "colo-countries": cmd_colo_countries, "colo-find": cmd_colo_find,
}

def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        die("команда: " + ", ".join(sorted(COMMANDS)))
    # Байты не-UTF-8 из конфига (surrogateescape в read) печатаем как «?», а не падаем
    sys.stdout.reconfigure(errors="replace")
    try:
        COMMANDS[sys.argv[1]](*sys.argv[2:])
    except TypeError as e:
        die("неверные аргументы %s: %s" % (sys.argv[1], e))
    except (OSError, ValueError) as e:
        die("%s: %s" % (sys.argv[1], e))


if __name__ == "__main__":
    main()
