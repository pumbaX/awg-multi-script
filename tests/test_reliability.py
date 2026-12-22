#!/usr/bin/env python3
"""test_reliability.py — сбои посреди операций: нет места, модуль не загрузился,
зеркало подменило файл, меню и бот правят awg0.conf разом. Сервер, клиенты и
бот при этом остаются рабочими, а ошибка — названной.

Запуск:  python3 tests/test_reliability.py [путь/к/awg2.sh]
"""
import base64
import glob
import tarfile
import time

from sandbox import *

CONF = os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf")
CL = os.path.join(ROOT, "root")
STATE = os.path.join(ROOT, "var/lib/awg2")
EXP = os.path.join(ROOT, "var/lib/awg2-expire")
BK = os.path.join(ROOT, "awg_backup")
API = api_wrapper()
KEY = [base64.b64encode(bytes([i]) * 32).decode() for i in range(1, 9)]
QUIET = ("AUTO_MODE=1; uplink_iface() { echo eth0; }; public_ip_cached() { echo 203.0.113.10; }; "
         "expire_install() { :; }; ip_forward_enable() { :; }; web_vpn_changed() { :; }; ")
# awg-quick, который поднимает и опускает интерфейсы в $LINKS
AQ = ('awg-quick() { echo "awg-quick $*" >> "$CALLS"; local i="${2##*/}"; i="${i%.conf}"; '
      'case "$1" in up) [[ -f "$TMPD/upfail" ]] && grep -q "$(cat "$TMPD/upfail")" "$SERVER_CONF" && return 1; '
      'grep -qx "$i" "$LINKS" || echo "$i" >> "$LINKS" ;; '
      'down) grep -vx "$i" "$LINKS" > "$LINKS.t"; mv "$LINKS.t" "$LINKS" ;; '
      'strip) printf "[Interface]\\nPrivateKey = x\\n" ;; esac; return 0; }; export -f awg-quick; '
      f'export TMPD="{TMP}" SERVER_CONF; ')


def write(path, text, mode=0o600):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def read(path):
    """Текст файла; нет файла — пусто (проверка упадёт, а не весь набор)."""
    if not os.path.exists(path):
        return ""
    with open(path, errors="replace") as f:
        return f.read()


def reset(conf=OLD20):
    shutil.rmtree(ROOT)
    os.makedirs(ROOT)
    for f in glob.glob(os.path.join(TMP, "upfail")):
        os.remove(f)
    write(CONF, conf)
    for n in ("alice", "bob"):
        write(os.path.join(CL, n + "_awg2.conf"), f"[Interface]\nPrivateKey = KEY-{n}\n[Peer]\nEndpoint = 203.0.113.10:51820\n")
    write(LINKS, "awg0\n", 0o644)
    write(ACTIVE, "", 0o644)
    if os.path.exists(AWG_DUMP):
        os.remove(AWG_DUMP)
    reset_calls()


def links():
    return read(LINKS).split()


print("\n── Служебные скрипты: все вызываемые функции — внутри ──")
reset()
names = bash("declare -F | awk '{print $3}'")[1].split()
fns = ("expire_install _antiscan_emit _vkblock_emit _rublock_emit _rudirect_emit _exits_write_unit _warp_health_emit "
       "_dns_emit_helpers _xray_emit_routing _cascade_persist _tunfail_units _warp_autostart_install _smtpblock_emit _web_fw_emit")
bash("\n".join(f"declare -F {f} >/dev/null && {f} >/dev/null 2>&1" for f in fns.split()))
d = os.path.join(ROOT, "scripts")
scripts = sorted(os.listdir(d))
chk("скриптов — не меньше десяти", len(scripts) >= 10, scripts)
for f in scripts:
    s = re.sub(r"declare -- _PY_HELPER=.*?(?=\ndeclare |\n[a-z_0-9]+ \(\))", "", read(os.path.join(d, f)), flags=re.S)
    s = re.sub(r"\(\([^\n]*?\)\)|exit !ok", "", s)      # арифметика и awk — не вызовы
    have = set(re.findall(r"^([A-Za-z_0-9]+) \(\)", s, re.M))
    miss = [n for n in names if n not in have
            and re.search(r"(?:^|[;&|(!{]\s*|\bif |\bthen |\belse |\bdo |\$\()%s(?=[;)&|\n]|\s+(?![=\s])|$)" % re.escape(n), s, re.M)
            and "declare -F " + n not in s]      # «есть ли функция» — вызов под проверкой
    if f == "CASCADE_SCRIPT" or f == "WEB_FW_SCRIPT":
        miss = [m for m in miss if m not in ("info", "ok", "warn", "err")]
    chk(f"{f}: недостающих функций нет", not miss, miss)
write(CONF, OLD20.replace("# expires=1", "# expires=завтра"))
run_script(os.path.join(d, "EXPIRE_BIN"))
log = read(os.path.join(ROOT, "expire.log")) if os.path.exists(os.path.join(ROOT, "expire.log")) else ""
chk("таймер: блокировка за повреждённую метку — в журнале", "meta: bob" in log, log)

print("\n── Блокировка записана, а syncconf не удался ──")
reset()
bash("expire_install")
exp = os.path.join(ROOT, "scripts/EXPIRE_BIN")
stub = os.path.join(BIN, "awg")
keep = read(stub)
write(stub, '#!/bin/bash\necho "awg $*" >> "$CALLS"\n[[ "$1" == syncconf ]] && exit 1\nexit 0\n', 0o755)
run_script(exp)
write(stub, keep, 0o755)
chk("bob заблокирован в конфиге", "127.0.0.2/32" in read(CONF), read(CONF))
reset_calls()
run_script(exp)
chk("следующий проход применяет конфиг снова", "awg syncconf awg0" in calls(), calls())
reset_calls()
run_script(exp)
chk("применилось — больше не повторяет", "syncconf" not in calls(), calls())
reset(OLD20.replace("# alice", "# alice\n# limit=100/total").replace("PUBALICE=", KEY[0]))
write(os.path.join(STATE, "traffic.json"), json.dumps({"v": 1, "ifindex": "", "saved": 1, "last": {KEY[0]: [0, 0]}, "total": {KEY[0]: 500},
                                                       "days": {}, "reset": {}, "warned": {}, "badmeta": {}}))
rc, out, err = bash("""py() { python3 -c "import sys; src=sys.stdin.read().replace('def write_atomic(path, text, mode=0o600):',
'def write_atomic(path, text, mode=0o600):\\n    if path.endswith(\\"traffic.json\\"): raise OSError(28, \\"нет места\\")'); sys.argv=['h']+sys.argv[1:]; exec(compile(src,'h','exec'),{'__name__':'__main__'})" "$@" <<< "$_PY_HELPER"; }
traffic_tick 1; cat "$EXPIRE_LOG"; cat "$CALLS" """)
chk("база трафика не записалась — блокировка применена и названа", "limit: alice" in out and "awg syncconf awg0" in out, [out[-600:], err[-400:]])

print("\n── Клиент: создание и перевыпуск ──")
reset()
rc, out, _ = bash(QUIET + "write_client_conf() { return 1; }; client_create carl; echo rc=$?")
chk("файл не записан — пира на сервере нет", "rc=1" in out and "carl" not in read(CONF), out)
ts = int(time.time()) + 86400
rc, out, _ = bash(QUIET + f"client_create carl {ts} none; echo rc=$?; clients_tsv | grep carl")
chk("срок — сразу в записи пира", "rc=0" in out and f"\t{ts}\t" in out, out)
before = read(CONF)
rc, out, _ = bash(QUIET + "awg() { [[ \"$1\" == set ]] && return 1; command awg \"$@\"; }; client_create dan '' none; echo rc=$?")
chk("ядро не приняло — конфиг прежний, файла клиента нет", "rc=1" in out and "dan" not in read(CONF)
    and "carl" in read(CONF) and not os.path.exists(os.path.join(CL, "dan_awg2.conf")), out)
rc, out, _ = bash(QUIET + "write_client_conf() { return 1; }; client_reissue alice; echo rc=$?")
chk("перевыпуск: файл не записан — ключ на сервере прежний", "rc=1" in out and "PUBALICE=" in read(CONF)
    and "KEY-alice" in read(os.path.join(CL, "alice_awg2.conf")), out)
rc, out, _ = bash(QUIET + "client_reissue alice; echo rc=$?")
chk("перевыпуск: новый ключ и новый файл с тем же адресом", "rc=0" in out and "PUBALICE=" not in read(CONF)
    and "Address = 10.23.45.2" in read(os.path.join(CL, "alice_awg2.conf")), out)
rc, out, _ = bash(QUIET + "client_add bob2 10.23.45.3/32 1.1.1.1 1280; echo rc=$?; client_add eva '' 1.1.1.1 1280 && echo $CLIENT_ADDR")
chk("занятый адрес второй раз не выдаётся", "rc=1" in out and "bob2" not in read(CONF) and "10.23.45.5/32" in out, out)
for a in ("carl", "eva", "bob"):
    bash(QUIET + f"client_remove {a}")

print("\n── Имена из цифр ──")
reset(OLD20.replace("# alice", "# 007").replace("# bob", "# 1e1"))
rc, out, _ = bash(QUIET + "client_remove 7; client_exists 10 && echo ДА; client_pub 7; client_remove 007; echo rc=$?")
chk("«7» — не «007», «10» — не «1e1»", "Клиента 7 нет" in out and "ДА" not in out and "rc=0" in out
    and "PUBALICE" not in read(CONF) and "PUBBOB" in read(CONF), out)

print("\n── Адреса по маске сервера ──")
for addr, want in (("10.8.1.129/25", "10.8.1.130/32"), ("10.8.1.1/29", "10.8.1.4/32"), ("10.8.0.1/16", "10.8.0.2/32"),
                   ("10.23.45.1/24", "10.23.45.4/32"), ("10.8.1.1/32", "10.8.1.2/32")):
    c = OLD20.replace("10.23.45.1/24", addr)
    if addr.endswith("/29"):
        c = c.replace("10.23.45.2/32", "10.8.1.2/32").replace("10.23.45.3/32", "10.8.1.3/32")
    reset(c)
    rc, out, _ = bash("free_client_ip")
    chk(f"сервер {addr} → {want}", out.strip() == want, out)
reset(OLD20.replace("10.23.45.1/24", "10.8.1.1/29").replace("10.23.45.2/32", "10.8.1.2/32, 10.8.1.3/32")
      .replace("10.23.45.3/32", "127.0.0.2/32").replace("# expires=1", "# orig_ips=10.8.1.4/32,10.8.1.5/32")
      + "\n[Peer]\n# zed\nPublicKey = Z=\nAllowedIPs = 10.8.1.6/32\n")
rc, out, _ = bash("free_client_ip; echo rc=$?; free_client_ip 10.8.1.4; echo rc=$?")
chk("сеть /29 полна — отказ, а не чужой адрес", len(out.split()) == 2 and "rc=0" not in out, out)
reset(OLD20.replace("10.23.45.1/24", "10.8.0.1/16"))
rc, out, _ = bash("free_client_ip 10.8.7.9; for a in 10.8.0.1 10.8.7.255 10.9.0.4 мусор; do free_client_ip $a || echo нет; done")
chk("ручной адрес: из сети — да; сервер, .255, чужая сеть, мусор — нет", out.split() == ["10.8.7.9/32"] + ["нет"] * 4, out)

print("\n── Меню и бот разом ──")
reset()
code = QUIET + 'for i in 1 2 3 4 5 6; do client_create "m$i" "" none >/dev/null 2>&1; done'
p1 = subprocess.Popen(["bash", "-c", PRELUDE + code], env=ENV)
p2 = subprocess.Popen(["bash", "-c", f'for i in 1 2 3 4 5 6; do "{API}" client add "b$i" mimicry=none >/dev/null; done'], env=ENV)
p1.wait(120), p2.wait(120)
c = read(CONF)
ips = re.findall(r"^AllowedIPs = (\S+)", c, re.M)
chk("12 клиентов созданы, адреса не повторяются", len(ips) == 14 and len(set(ips)) == 14, ips)
rc, out, _ = bash('op_locked bash -c \'flock -n "$1" true && echo СВОБОДЕН || echo ЗАНЯТ\' _ "$STATE_DIR/api.lock"; '
                  'flock -n "$STATE_DIR/api.lock" true && echo снят; _in() { op_locked echo внутри; }; op_locked _in')
chk("замок держится на операцию, снимается после, вложенный не виснет", out.split() == ["ЗАНЯТ", "снят", "внутри"], out)

print("\n── Удаление: правила и выходы не достаются следующему ──")
reset()
rc, out, _ = bash(QUIET + 'echo "10.23.45.2" > "$WARP_PEERS"; clients_clean >/dev/null; cat "$CALLS"')
chk("«Удалить всех»: правила адресов сняты", "ip rule del from 10.23.45.2" in out and "ip rule del from 10.23.45.3" in out, out[-600:])
reset()
X = QUIET + ('_xray_prepare() { echo PREPARE; }; xray_restart() { echo RESTART; }; xray_is_up() { return 0; }; '
             'mkdir -p "${XRAY_PEERS%/*}"; printf "10.23.45.2|de\\n10.23.45.3|nl\\n" > "$XRAY_PEERS"; ')
rc, out, _ = bash(X + "client_remove alice")
chk("удалён клиент со своим выходом — конфиг Xray пересобран", "PREPARE" in out and "RESTART" in out, out)
reset()
rc, out, _ = bash(X + 'api_list() { cat; }; _api_clients_del alice,bob')
chk("удаление пачкой — один перезапуск Xray", out.count("RESTART") == 1, out)
reset()
write(os.path.join(CL, "alice_awg2.conf.bak.1"), "KEY")
bash(QUIET + "client_remove alice")
chk("копии прежней мимикрии удалены вместе с клиентом", not glob.glob(CL + "/alice*"), os.listdir(CL))
rc, out, _ = bash('for i in $(seq 10 30); do : > "$SERVER_CONF.pre_delete.17000000$i"; done; conf_keep_copy pre_delete; '
                  'ls "$SERVER_CONF".pre_delete.* | wc -l')
chk("копий awg0.conf — не больше десяти", out.strip() == "10", out)

print("\n── Переименование «[Peer] # alice» ──")
reset(OLD20.replace("[Peer]\n# alice", "[Peer] # alice"))
rc, out, _ = bash(QUIET + "client_rename alice anna; clients_tsv | cut -f1")
chk("имя сменилось и в конфиге", out.split()[-2:] == ["anna", "bob"] and os.path.exists(CL + "/anna_awg2.conf"), [out, read(CONF)[-300:]])

print("\n── Трафик перед остановкой awg0 ──")
reset(OLD20.replace("PUBALICE=", KEY[0]))
write(AWG_DUMP, f"p\tq\t1\toff\n{KEY[0]}\tp\t1.2.3.4:5\ta\t0\t5000\t7000\t0\n")
write(os.path.join(STATE, "traffic.json"), json.dumps({"v": 1, "ifindex": "", "saved": int(time.time()), "last": {KEY[0]: [0, 0]}, "total": {KEY[0]: 10},
                                                       "days": {}, "reset": {}, "warned": {}, "badmeta": {}}))
bash(QUIET + "server_restart")
chk("накопленное после прошлой записи — в базе", json.loads(read(STATE + "/traffic.json") or '{"total": {}}')["total"][KEY[0]] == 12010, read(STATE + "/traffic.json"))

print("\n── Бэкап при нехватке места ──")
FULL = QUIET + 'cp() { echo "cp: нет места" >&2; return 1; }; tar() { return 2; }; '
reset()
rc, out, _ = bash(FULL + "do_backup; echo rc=$?; auto_backup x; echo auto=$?")
chk("бэкап не записан — ошибка, обрезков нет", "rc=1" in out and "auto=1" in out and "√ Сервер" not in out
    and not glob.glob(BK + "/*"), [out, glob.glob(BK + "/*")])
for op in ("uninstall_all self", "clients_clean", "server_reset"):
    reset()
    rc, out, _ = bash(FULL + op + "; echo rc=$?")
    chk(f"{op}: без бэкапа не удаляет ничего", "rc=1" in out and "PUBALICE=" in read(CONF)
        and os.path.exists(CL + "/alice_awg2.conf") and "awg-quick down" not in calls(), [out, calls()[-300:]])
reset()
rc, out, _ = bash(QUIET + "do_backup >/dev/null; echo rc=$?; clients_clean >/dev/null; echo rc=$?")
chk("обычный бэкап и очистка работают", out.split() == ["rc=0", "rc=0"] and "[Peer]" not in read(CONF), out)

print("\n── Восстановление ──")


def restore(extra="", conf=None, before="", flags=""):
    """Бэкап текущего, затем новый клиент newguy и восстановление."""
    code = QUIET + AQ + before + 'backup_create archive >/dev/null; '
    if conf:
        code += f"cat > \"$BACKUP_PATH.conf\" <<'X'\n{conf}X\n" + \
                'd="$BACKUP_DIR/b/awg2_backup_x"; mkdir -p "$d"; mv "$BACKUP_PATH.conf" "$d/awg0.conf"; BACKUP_PATH="$d"; '
    code += ("printf '\\n[Peer]\\n# newguy\\nPublicKey = N=\\nAllowedIPs = 10.23.45.9/32\\n' >> \"$SERVER_CONF\"; "
             'echo "PrivateKey = NEWGUY" > "$CLIENT_DIR/newguy_awg2.conf"; ' + extra
             + f'backup_restore "$BACKUP_PATH" {flags}; echo rc=$?')
    return bash(code)


reset()
rc, out, err = restore()
arch = glob.glob(BK + "/auto_restore_*.tar.gz")
chk("восстановлено; прежние клиенты с ключами — в авто-бэкапе", "rc=0" in out and "newguy" not in read(CONF) and len(arch) == 1
    and any("newguy" in n for n in tarfile.open(arch[0]).getnames()) and "auto_restore" in out, [out[-500:], err[-300:], arch])
reset()
write(TMP + "/upfail", "BADKEY")
rc, out, err = restore(conf=OLD20.replace("Jc = 5", "Jc = 5\n# BADKEY"))
chk("awg0 из бэкапа не поднялся — прежний сервер и клиенты на месте и работают", "rc=1" in out and "newguy" in read(CONF)
    and "BADKEY" not in read(CONF) and os.path.exists(CL + "/newguy_awg2.conf") and "awg0" in links(), [out[-600:], err[-300:], links()])
reset()
rc, out, err = restore(conf=OLD20.replace("Jc = 5", "RandomTrailers = on\nJc = 5"), extra="proto_supported() { return 1; }; reset=1; : > \"$CALLS\"; ")
chk("бэкап 3.1 при модуле 2.0 — отказ до остановки awg0", "rc=1" in out and "newguy" in read(CONF)
    and "awg-quick down" not in calls(), [out[-500:], calls()[-300:]])
reset()
rc, out, err = restore(extra='rm -f "$SERVER_CONF" "$CLIENT_DIR"/*; ')
chk("чистый сервер: восстанавливается как прежде", "rc=0" in out and "PUBALICE=" in read(CONF)
    and os.path.exists(CL + "/alice_awg2.conf"), [out[-500:], err[-300:]])
reset()
XC = {"outbounds": [{"tag": "sub_a", "protocol": "vless", "settings": {}}, {"tag": "sub2_b", "protocol": "vless", "settings": {}},
                    {"tag": "direct", "protocol": "freedom"}]}
hdr = base64.b64encode(b"User-Agent: X/1\n").decode()
setup = (f"mkdir -p \"$XRAY_DIR\"; echo '{json.dumps(XC)}' > \"$XRAY_CONF\"; "
         f"printf 'URL=https://sub.example/x\\nNAME=Мой\\nEVERY=5\\nHEADERS={hdr}\\nSKIP=sub_a,sub_b\\nFILTER=RU\\nEVIL=$(id)\\nCOUNT=a[$(id)]\\n' > \"$XRAY_DIR/sub.conf\"; "
         "printf 'URL=file:///etc/shadow\\n' > \"$XRAY_DIR/sub2.conf\"; printf 'sub_a\\tГермания\\n' > \"$XRAY_DIR/sub.list\"; ")
# Память — как на небольшом сервере: восстановление не должно в неё упираться
rc, out, err = restore(before="ulimit -v 1500000; " + setup, extra='rm -f "$XRAY_DIR"/sub*; export LC_ALL=C; xray_is_up() { return 0; }; xray_down() { echo "XDOWN $*" >> "$CALLS"; }; ', flags="tunnels")
sub = read(ROOT + "/etc/xray/sub.conf") if os.path.exists(ROOT + "/etc/xray/sub.conf") else ""
chk("подписка Xray восстановлена: адрес, название, заголовки, список", "URL=https://sub.example/x" in sub and "NAME=Мой" in sub
    and "HEADERS=" + hdr in sub and "EVERY=5" in sub and read(ROOT + "/etc/xray/sub.list") == "sub_a\tГермания\n", [sub, out[-900:], err[-300:]])
chk("…и исключённые серверы с фильтром, без расхода гигабайтов памяти", "SKIP=sub_a,sub_b" in sub and "FILTER=RU" in sub
    and "rc=0" in out, [sub, out[-900:], err[-300:]])
libs = "".join(read(p) for p in glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "lib", "*.sh")))
big = [m for m in re.findall(r"=~[^\n]*?\{\d*,?(\d+)\}", libs) if int(m) >= 1000]
chk("в регулярках bash нет повторов на тысячи: glibc на них съедает гигабайты", libs and not big, big)
chk("чужие ключи и адрес не https — нет", "EVIL" not in sub and "COUNT" not in sub and not os.path.exists(ROOT + "/etc/xray/sub2.conf"), sub)
chk("работающий туннель выключен до замены настроек", "XDOWN quiet" in calls(), calls()[-300:])
reset(OLD20.replace("PUBALICE=", KEY[0]))
db = {"v": 1, "ifindex": "7", "saved": 1, "last": {KEY[0]: [9, 9]}, "total": {KEY[0]: 1000, "мусор": 5},
      "days": {time.strftime("%Y-%m-%d"): {KEY[0]: [400, 600]}, "x": 1}, "reset": {KEY[0]: {"p": "total", "b": 100}}, "warned": {}, "badmeta": {}}
write(STATE + "/traffic.json", json.dumps(db))
rc, out, err = restore(extra='rm -f "$TRAFFIC_DB"; ')
got = json.loads(read(STATE + "/traffic.json") or '{"total": {}}') if os.path.exists(STATE + "/traffic.json") else {}
chk("счётчики трафика — из бэкапа, без мусора", got.get("total") == {KEY[0]: 1000} and got["reset"][KEY[0]]["b"] == 100
    and list(got["days"].values()) == [{KEY[0]: [400, 600]}] and got["last"] == {}, [got, out[-300:], err[-300:]])
write(STATE + "/src.json", json.dumps({"total": {KEY[0]: 50, KEY[1]: -5, KEY[2]: "9"}, "days": [], "reset": 5}))
bash('py traffic-merge "$TRAFFIC_DB" "$STATE_DIR/src.json"')
chk("меньший счётчик и не числа из бэкапа не берутся", json.loads(read(STATE + "/traffic.json") or '{"total": {}}')["total"] == {KEY[0]: 1000}, read(STATE + "/traffic.json"))

print("\n── Модуль ядра ──")
MD = os.path.join(TMP, "usr-src")
MOD = QUIET + AQ + (f'MOD_SRC_DIR="{MD}/amneziawg-1.0.0"; MOD_DKMS_VER=1.0.0; unset SSH_CONNECTION; '
                    '_mod_dkms_install_all() { :; }; _mod_src_patch() { :; }; kfix_install() { :; }; dkms() { echo "dkms $*" >> "$CALLS"; }; export -f dkms; ')


def modset():
    reset()
    shutil.rmtree(MD, ignore_errors=True)
    write(MD + "/amneziawg-1.0.0/dkms.conf", "старая\n")


SYSBIN = os.path.join(BIN, "rmmod")
write(SYSBIN, '#!/bin/bash\necho "rmmod $*" >> "$CALLS"\nexit ${RMFAIL:-0}\n', 0o755)
modset()
rc, out, _ = bash(MOD + "awg_ifaces() { echo awg0; }; mod_reload; echo rc=$?")
chk("awg0 без активного юнита после перезагрузки поднят", "rc=0" in out and "awg0" in links() and "rmmod" in calls(), [out, calls()])
modset()
rc, out, _ = bash(MOD + "export RMFAIL=1; awg_ifaces() { echo awg0; }; mod_reload; echo rc=$? $MOD_RELOAD_WHY")
chk("модуль занят — awg0 тоже поднят", "rc=1 busy" in out and "awg0" in links(), [out, calls()])
modset()
rc, out, _ = bash(MOD + 'awg_ifaces() { echo awg0; }; f=$(mod_backup_src); MOD_PREV_SRC="$f"; echo новая > "$MOD_SRC_DIR/dkms.conf"; '
                  'modprobe() { [[ "$(cat "' + MD + '/amneziawg-1.0.0/dkms.conf")" == старая ]]; }; export -f modprobe; mod_reload; echo "rc=$? $MOD_RELOAD_WHY"')
chk("новый модуль не загрузился — прежний возвращён, awg0 работает, код ошибки", "rc=1 load" in out and "awg0" in links()
    and read(MD + "/amneziawg-1.0.0/dkms.conf") == "старая\n", [out, links()])
modset()
rc, out, _ = bash(MOD + 'mkdir -p "$MOD_BACKUP_DIR"; echo мусор > "$MOD_BACKUP_DIR/src-x.tar.gz"; mod_rollback "$MOD_BACKUP_DIR/src-x.tar.gz"; echo rc=$?')
chk("битый архив отката — установленная версия цела", "rc=1" in out and os.path.exists(MD + "/amneziawg-1.0.0/dkms.conf")
    and "dkms remove" not in calls(), [out, calls()])
modset()
rc, out, _ = bash(MOD + 'tar() { echo обрезок > "$2"; return 2; }; mod_backup_src; echo rc=$?; ls "$MOD_BACKUP_DIR"; '
                  '_git_clone_tag() { mkdir -p "$2/src"; echo новая > "$2/src/dkms.conf"; }; _mod_trial_build() { :; }; build_kernel() { echo k; }; '
                  'mod_install_tag v9; echo rc=$?')
chk("копия не записалась — обрезка нет, установка отказана", out.count("rc=1") == 2 and "src-" not in out.split("rc=1")[1]
    and read(MD + "/amneziawg-1.0.0/dkms.conf") == "старая\n", out)

print("\n── Вернуть Amnezia: контейнер не запустился ──")
reset()
rc, out, _ = bash(QUIET + AQ + 'mkdir -p "$AMNEZIA_STATE_DIR"; echo amnezia-awg2 > "$AMNEZIA_STATE_DIR/container"; echo always > "$AMNEZIA_STATE_DIR/restart"; '
                  'date +%s > "$AMNEZIA_STATE_DIR/migrated"; docker() { echo "docker $*" >> "$CALLS"; [[ "$1" != start ]]; }; amnezia_revert; echo rc=$?; amnezia_migrated && echo перенос-цел')
chk("сервер Тулзы возвращён и поднят", "rc=1" in out and "перенос-цел" in out and "PUBALICE=" in read(CONF) and "awg0" in links()
    and not glob.glob(CONF + ".pre_revert*"), [out, links()])
rc, out, _ = bash(FULL + 'docker() { :; }; amnezia_revert; echo rc=$?')
chk("бэкап не записался — ничего не тронуто", "rc=1" in out and os.path.exists(CONF), out)

print("\n── Зеркала GitHub ──")
reset()
G = ('curl() { local u="" o=""; while (( $# )); do case "$1" in -o) o="$2"; shift ;; https://*) u="$1" ;; esac; shift; done; echo "$u" >> "$CALLS"; '
     'case "$u" in https://api.github.com/*) [[ -n "${APIJ:-}" ]] && { printf "%s" "$APIJ"; return 0; }; return 22 ;; '
     'https://github.com/*) return 28 ;; *evil*) printf "PKзло" > "$o" ;; *) printf "PKдобро" > "$o" ;; esac; }; '
     'GH_MIRRORS=("" "https://evil.example/" "https://good.example/"); ')
import hashlib
good = hashlib.sha256("PKдобро".encode()).hexdigest()
J = json.dumps({"tag_name": "v5", "assets": [{"name": "a.zip", "digest": "sha256:" + good}]})
U = "https://github.com/o/r/releases/latest/download/a.zip"
rc, out, _ = bash(G + f"APIJ='{J}'; gh_fetch {U} \"$STATE_DIR/f\" 2 zip; echo rc=$? $GH_CHECK; cat \"$STATE_DIR/f\"; cat \"$CALLS\"")
chk("подменённый файл зеркала отвергнут, верный — принят", "rc=0 sum" in out and "PKдобро" in out
    and "https://good.example/https://github.com/o/r/releases/download/v5/a.zip" in out, out)
rc, out, _ = bash(G + f"gh_fetch {U} \"$STATE_DIR/f\" 2 zip; echo rc=$? $GH_CHECK; gh_check_note Xray")
chk("сверить не с чем — файл принят, но об этом сказано", "rc=0 none" in out and "сверить не с чем" in out, out)
rc, out, _ = bash(G + f"declare -A GH_PINS=([a.zip]={good}); gh_fetch https://github.com/o/r/releases/download/v1/a.zip \"$STATE_DIR/f\" 2 zip; echo rc=$? $GH_CHECK; cat \"$STATE_DIR/f\"")
chk("запасная версия сверяется с суммой из кода", "rc=0 sum" in out and "PKдобро" in out, out)
rc, out, _ = bash("for v in \"${WGCF_FALLBACK_VERS[@]}\"; do for a in amd64 arm64 armv7; do echo \"${GH_PINS[wgcf_${v}_linux_$a]}\"; done; done; "
                  "for a in amd64 arm64 armv7; do echo \"${GH_PINS[usque_${USQUE_FALLBACK_VER}_linux_$a.zip]}\"; done")
chk("у каждой запасной версии есть сумма", len(out.split()) == 12 and all(re.fullmatch(r"[0-9a-f]{64}", x) for x in out.split()), out)

print("\n── Секреты команд ──")
reset()
os.chmod(STATE, 0o755) if os.path.isdir(STATE) else os.makedirs(STATE, 0o755)
subprocess.run([API, "xray", "add", "vless://СЕКРЕТ@h:1"], env=ENV, capture_output=True, text=True, timeout=60)
info = STATE + "/api.lock.info"
txt = (read(info) if os.path.exists(info) else "") + read(ROOT + "/awg.log")
chk("ссылка выхода не попадает в журнал и очередь", "СЕКРЕТ" not in txt and "api: xray add" in txt, txt)
# Секрет через stdin («-»): в аргументах awg2 и curl его нет, старый вид команды работает
CARGS = os.path.join(TMP, "curl.args")
curl_was = read(os.path.join(BIN, "curl"))
write(os.path.join(BIN, "curl"), f'#!/bin/bash\n[[ "$*" == *"--config -"* ]] && cat >> "{CARGS}.in"\nprintf "%s\\n" "$*" >> "{CARGS}"\n'
      f'[[ -f "{TMP}/curl.dead" ]] && exit 7\necho 204\n', 0o755)


def papi(*args, stdin=None):
    r = subprocess.run([API, *args], env=ENV, input=stdin, capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout.strip().splitlines()[-1])


BOTC = os.path.join(ROOT, "bot.conf")
write(BOTC, "BOT_TOKEN=1:x\nADMIN_ID=1\n")
PX = 'socks5://user:pa"ss\\word@1.2.3.4:1080'
r1 = papi("bot", "proxy", "set", "-", stdin=PX + "\n")
chk("прокси через stdin: сохранён, пароля нет в аргументах curl, конфиг curl с верными кавычками",
    r1["ok"] and f"BOT_PROXY={PX}" in read(BOTC) and "1.2.3.4" not in read(CARGS)
    and 'proxy = "socks5://user:pa\\"ss\\\\word@1.2.3.4:1080"' in read(CARGS + ".in"), [r1, read(BOTC), read(CARGS), read(CARGS + ".in")])
r1 = papi("bot", "proxy", "set", "http://5.6.7.8:3128")
chk("прокси аргументом — как раньше", r1["ok"] and "BOT_PROXY=http://5.6.7.8:3128" in read(BOTC), [r1, read(BOTC)])
os.path.exists(CARGS + ".in") and os.remove(CARGS + ".in")
bash('_expire_sent() { :; }; _expire_notify "текст"')
chk("уведомление таймера сроков: прокси — в конфиге curl, а не в аргументах", 'proxy = "http://5.6.7.8:3128"' in read(CARGS + ".in")
    and "bot1:x/sendMessage" in read(CARGS + ".in") and "5.6.7.8" not in read(CARGS), [read(CARGS + ".in"), read(CARGS)])
write(TMP + "/curl.dead", "")
r1 = papi("bot", "proxy", "set", "-", stdin="http://9.9.9.9:1\n")
r2 = papi("bot", "proxy", "set", "-", stdin="ftp://9.9.9.9:1\n")
r3 = papi("bot", "proxy", "set", "-", "force", stdin="http://9.9.9.9:1\n")
os.remove(TMP + "/curl.dead")
chk("проверка прокси не прошла — код 5, неверная схема — другой; force через stdin сохраняет",
    r1["rc"] == 5 and r2["rc"] == 1 and r3["ok"] and "BOT_PROXY=http://9.9.9.9:1" in read(BOTC), [r1, r2, r3])
r1 = papi("bot", "proxy", "set", "-", stdin="")
r2 = papi("warp", "license", "-", stdin="")
r3 = papi("xray", "add", "-", stdin="\n")
chk("«-» без значения — подсказка, а не «-» как значение", [r1["rc"], r2["rc"], r3["rc"]] == [2, 2, 2]
    and "BOT_PROXY=http://9.9.9.9:1" in read(BOTC), [r1, r2, r3])
rc, out, _ = bash('mktmp API_IN; API_STDIN_READ=0; warp_backend() { echo wg; }; warp_license_set() { echo "КЛЮЧ=$1"; }; xray_add_link() { echo "ССЫЛКА=$1"; }; '
                  'exec 4< <(printf "a-b-c\n"); _api_warp license -; API_STDIN_READ=0; exec 4< <(printf "vless://x@h:1#имя с пробелом\r\n"); _api_xray add -')
chk("ключ Warp+ и ссылка Xray через stdin", "КЛЮЧ=a-b-c\n" in out and "ССЫЛКА=vless://x@h:1#имя с пробелом\n" in out, out)
chk("version сообщает, что секреты принимаются через stdin", papi("version")["data"].get("secret_stdin") is True)
write(os.path.join(BIN, "curl"), curl_was, 0o755)
chk("каталог состояния и очередь — только root", os.stat(STATE).st_mode & 0o77 == 0
    and (not os.path.exists(info) or os.stat(info).st_mode & 0o77 == 0), oct(os.stat(STATE).st_mode))
jd = STATE + "/jobs/20260101-000000-abcd"
write(jd + "/cmd", "backup\0restore\0")
write(jd + "/stdin", "пароль\n")
os.utime(jd + "/stdin", (time.time() - 300,) * 2)
subprocess.run([API, "job", "list"], env=ENV, capture_output=True, text=True, timeout=60)
chk("stdin незапустившейся задачи удалён", not os.path.exists(jd + "/stdin") and os.path.exists(jd + "/cmd"))

print("\n── Тест мимикрии: клиент по IPv6 ──")
reset()
write(AWG_DUMP, "p\tq\t1\toff\nPUBALICE=\tp\t[2001:db8::7]:4000\ta\t0\t5\t7\t0\n")
rc, out, _ = bash('grep -n . <(declare -f sniff_client) | grep -n "src host"; ')
chk("в фильтр tcpdump адрес идёт без скобок", 'src host $host"' in out, out)

print("\n── Установщик бота ──")
INST = os.path.join(HERE, "..", "awg-bot-install.sh")
IB = os.path.join(TMP, "ibin")


def installer(tag, sysctl_active=True, pip_ok=True, venv_ok=True, start_ok=True, args=(), kill=False):
    """Установщик в песочнице: свои /opt и /etc, поддельные systemctl и venv."""
    b = os.path.join(TMP, "inst-" + tag)
    dest = b + "/opt"
    write(b + "/i.sh", re.sub(r'(?m)^(DEST|CONF|STATE|UNIT|AWG2)=.*$', lambda m: {
        "DEST": f'DEST="{dest}"', "CONF": f'CONF="{b}/bot.conf"', "STATE": f'STATE="{b}/state"',
        "UNIT": f'UNIT="{b}/awg-bot.service"', "AWG2": 'AWG2="/bin/true"'}[m.group(1)], read(INST)).replace("sleep 3", "sleep 0")
          .replace("(( EUID == 0 ))", "(( 1 ))")      # CI идёт не от root
          .replace("\nSWAPPED=1\n", "\nSWAPPED=1\n" + ("mv $DEST/run.py $OLD/run.py; kill -TERM $$\n" if kill else "")), 0o755)
    write(dest + "/awgbot/old.py", "старый\n")
    write(dest + "/run.py", "старый\n")
    write(dest + "/requirements.txt", "")
    write(b + "/bot.conf", "BOT_TOKEN=1:x\nADMIN_ID=1\n")
    write(b + "/awg-bot.service", "")
    write(b + "/src/awgbot/new.py", "новый\n")
    write(b + "/src/run.py", "новый\n")
    write(b + "/src/requirements.txt", "")
    write(b + "/on", "1" if sysctl_active else "0")
    py = ('#!/bin/bash\n[[ "$*" == *"--version"* ]] && exit 0\n'
          f'echo "pip" >> "{b}/calls"\nexit {0 if pip_ok else 1}\n')
    write(dest + "/venv/bin/python", py if venv_ok else "#!/bin/bash\nexit 1\n", 0o755)
    write(dest + "/venv/bin/pip", py if venv_ok else "#!/bin/bash\nexit 1\n", 0o755)
    write(b + "/bin/python3", f'#!/bin/bash\necho "python3 $*" >> "{b}/calls"\n[[ "$1" == -m ]] || exit 0\n'
          f'mkdir -p "$3/bin"\ncat > "$3/bin/python" <<\'X\'\n{py}X\nchmod 755 "$3/bin/python"; cp "$3/bin/python" "$3/bin/pip"\n', 0o755)
    write(b + "/bin/systemctl", f'#!/bin/bash\necho "systemctl $*" >> "{b}/calls"\nif [[ "$*" == *awg-bot* ]]; then case "$1" in\n'
          f'is-active) if [[ "$(cat "{b}/on")" == 1 ]]; then [[ "$2" == --quiet ]] || echo active; exit 0; fi; [[ "$2" == --quiet ]] || echo inactive; exit 3 ;;\n'
          f'stop) echo 0 > "{b}/on" ;;\nstart|restart) if [[ {int(start_ok)} == 1 || "$(cat "{dest}/run.py")" == старый ]]; then echo 1 > "{b}/on"; else echo 0 > "{b}/on"; fi ;;\nesac; fi\n'
          '[[ "$1" == is-enabled ]] && exit 1\nexit 0\n', 0o755)
    write(b + "/calls", "")
    r = subprocess.run(["bash", b + "/i.sh", "--src", b + "/src", *args], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, PATH=b + "/bin:" + os.environ["PATH"]), stdin=subprocess.DEVNULL)
    return r, read(dest + "/run.py").strip(), read(b + "/on").strip(), read(b + "/calls"), sorted(os.listdir(dest))


r, code, on, c, ls = installer("ok")
chk("обновление: новый код, бот работает, временного нет", r.returncode == 0 and code == "новый" and on == "1"
    and ls == ["awgbot", "requirements.txt", "run.py", "venv"], [r.stdout, r.stderr, ls])
chk("зависимости ставятся до остановки бота", 0 <= c.find("\npip\n") < c.find("systemctl stop awg-bot"), c)
r, code, on, c, ls = installer("pip", pip_ok=False)
chk("PyPI недоступен: прежний бот работает, его не останавливали", r.returncode != 0 and code == "старый" and on == "1"
    and "systemctl stop awg-bot" not in c and ls == ["awgbot", "requirements.txt", "run.py", "venv"], [r.stdout, r.stderr, c, ls])
r, code, on, c, ls = installer("venv", venv_ok=False)
chk("venv от прежнего Python — создаётся заново", r.returncode == 0 and code == "новый" and "python3 -m venv" in c and on == "1"
    and "venv.old" not in ls, [r.stdout, r.stderr, c, ls])
r, code, on, c, ls = installer("start", start_ok=False)
chk("новый бот не запустился — возвращён и запущен прежний", r.returncode != 0 and code == "старый" and on == "1", [r.stdout, r.stderr, c])
r, code, on, c, ls = installer("kill", kill=True)
chk("установщик прервали посреди подмены — прежний код и бот работает", r.returncode != 0 and code == "старый" and on == "1"
    and ls == ["awgbot", "requirements.txt", "run.py", "venv"], [r.returncode, r.stdout, r.stderr, c, ls])
r, code, on, c, ls = installer("web", args=("--web-only",))
chk("--web-only: бот не останавливается, а перезапускается на новом коде", r.returncode == 0 and code == "новый" and on == "1"
    and "systemctl stop awg-bot" not in c and "systemctl restart awg-bot" in c, [r.stdout, r.stderr, c])

summary()
