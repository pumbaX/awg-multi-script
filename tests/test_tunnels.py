#!/usr/bin/env python3
"""
test_tunnels.py — туннели и файрвол в работе: перезапуски, сбои, восстановление.

Настоящие функции awg2 в песочнице; `ip rule`/`ip route` — эмулятор ядра
(ipemu.py), systemctl помнит, что запущено и что в автозапуске. На настоящем
ядре то же проверяет test_kernel_routing.py.

Запуск:  python3 tests/test_tunnels.py [путь/к/awg2.sh]
"""
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sandbox import *  # noqa: E402,F401,F403

RT = os.path.join(TMP, "rtbin")
os.makedirs(RT)
shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ipemu.py"), os.path.join(RT, "ipemu"))
TOOLS = {
    # Интерфейсы — строки $LINKS; правила и маршруты — эмулятор
    "ip": r'''
if [[ "$1" == link && "$2" == add ]]; then
  for a in "$@"; do case "$a" in warp0|xray0|tun0|awg-exit-*) grep -qx "$a" "$LINKS" || echo "$a" >> "$LINKS" ;; esac; done; exit 0
fi
if [[ "$1" == link && "$2" == del ]]; then for a in "$@"; do sed -i "/^$a\$/d" "$LINKS"; done; exit 0; fi
if [[ "$1" == -d && "$2" == link ]]; then exit 0; fi
if [[ "$1" == rule || "$1" == route ]]; then exec python3 "${0%/*}/ipemu" "$@"; fi
exec "$REALIP" "$@"''',
    # Запущенные — $ACTIVE, автозапуск — $ACTIVE.enabled, упавшие — $ACTIVE.failed
    "systemctl": r'''
echo "systemctl $*" >> "$CALLS"
E="$ACTIVE.enabled"; touch "$E" "$ACTIVE"
[[ "$1" == --no-block ]] && shift; v="$1"; shift; now=0; us=()
for a in "$@"; do case "$a" in --now) now=1 ;; -*) ;; *) us+=("$a") ;; esac; done
add() { grep -qxF -- "$2" "$1" || echo "$2" >> "$1"; }
rem() { grep -vxF -- "$2" "$1" > "$1.t"; cat "$1.t" > "$1"; }
for u in "${us[@]}"; do case "$v" in
  is-active) grep -qxF -- "$u" "$ACTIVE"; exit ;;
  is-enabled) grep -qxF -- "$u" "$E"; exit ;;
  is-failed) grep -qxF -- "$u" "$ACTIVE.failed" 2>/dev/null; exit ;;
  enable) add "$E" "$u"; (( now )) && add "$ACTIVE" "$u" ;;
  disable) rem "$E" "$u"; (( now )) && rem "$ACTIVE" "$u" ;;
  start|restart) add "$ACTIVE" "$u"
    [[ "$u" == awg-usque.service ]] && ip link add warp0
    [[ "$u" == awg-xray.service ]] && ip link add xray0
    [[ "$u" == awg-xray-routing.service && -f "$XRS" ]] && bash "$XRS" start ;;
  stop) was=0; grep -qxF -- "$u" "$ACTIVE" && was=1; rem "$ACTIVE" "$u"
    (( was )) && [[ "$u" == awg-usque.service ]] && ip link del warp0
    [[ "$u" == awg-xray-routing.service && -f "$XRS" ]] && bash "$XRS" stop
    [[ "$u" == awg-xray.service ]] && ip link del xray0 ;;
esac; done
exit 0''',
    "ping": '[[ ! -e "$CALLS.noping" ]]',
}
for name, body in TOOLS.items():
    with open(os.path.join(RT, name), "w") as f:
        f.write("#!/usr/bin/env bash\n" + body + "\n")
    os.chmod(os.path.join(RT, name), 0o755)
ENV.update(XRAY_ROUTE_WAIT="0", XRS=os.path.join(ROOT, "scripts/XRAY_ROUTING_SCRIPT"), RT_DIR=os.path.join(TMP, "rt"),
           REALIP=os.path.join(BIN, "ip"), PATH=RT + ":" + ENV["PATH"])
os.makedirs(ENV["RT_DIR"])
for d in ("etc/amnezia/amneziawg", "etc/wireguard"):
    os.makedirs(os.path.join(ROOT, d), exist_ok=True)
CONF = os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf")
with open(os.path.join(ROOT, "etc/wireguard/warp0.conf"), "w") as f:
    f.write("[Interface]\nPrivateKey = a\nAddress = 172.16.0.2/32\nMTU = 1280\n[Peer]\nPublicKey = b\nEndpoint = 162.159.192.1:2408\n")
fake_xray()
# Удаление юнита — и из автозапуска; ждать в тестах нечего. Каталог WARP — в
# песочнице: настоящий /etc/wireguard без root не создать (CI идёт не от root)
PRE = ('_warp_deps() { mkdir -p "$(dirname "$WARP_CONF")"; }; remove_unit() { systemctl disable --now "$@"; }; sleep() { :; }; iface_egress_ip() { echo 1.2.3.4; }; '
       'g() { ip route get 8.8.8.8 from "${1:-10.23.45.2}" iif awg0 2>&1; }; auto_backup() { :; }; ')
ID = "0378c8eb-6544-478e-837d-c3599ef8e73d"
XR = ('py xray-default "$XRAY_CONF"; for h in de nl; do xray_add_link '
      f'"vless://{ID}@$h.example.com:443?security=tls&type=tcp#x" >/dev/null 2>&1; done; ')
BLOCK = 'mkdir -p "${TUNFAIL_CONF%/*}"; printf "xray=block\\nwarp=block\\nexits=block\\n" > "$TUNFAIL_CONF"; '


def fresh():
    shutil.rmtree(ENV["RT_DIR"])
    os.makedirs(ENV["RT_DIR"])
    for f in (LINKS, ACTIVE, ACTIVE + ".enabled", ACTIVE + ".failed", CALLS):
        open(f, "w").close()
    with open(LINKS, "w") as f:
        f.write("awg0\n")
    if os.path.exists(CALLS + ".noping"):
        os.remove(CALLS + ".noping")
    with open(CONF, "w") as f:
        f.write(OLD20)
    bash('rm -rf "$WARP_DIR" "$XRAY_DIR" "$TUNFAIL_CONF" "$TUNFAIL_RUN"-* "$WARP_PEERS" "$XRAY_PEERS" "$EXITS_PEERS" "$EXITS_STATE" '
         '"$EXITS_HEALTH_DIR" "$WARP_BACKEND_FILE" "$WARP_HEALTH_RETRY" "$WARP_HEALTH_FAILS" "$WARP_HEALTH_LOG" "$WARP_AUTOPILOT_LAST" '
         '"$AWG_DIR"/awg-exit-*; mkdir -p "$WARP_DIR" "$XRAY_DIR"')


def run(code):
    rc, out, err = bash(PRE + code)
    return re.sub(r"\x1b\[[0-9;]*m", "", out + err)


HELD, VIA0 = re.compile("No route|nreachable"), "dev eth0"

print("── Перезапуск туннеля и «блокировать» ──")
fresh()
out = run(XR + BLOCK + '''xray_up | tail -1; echo "A $(g)"
eval "$(declare -f xray_test | sed '1s/xray_test/xt0/')"; xray_test() { echo "MID $(g)" >&2; xt0 "$@"; }
xray_restart; echo "B $(g)"''')
chk("Xray: во время перезапуска клиенты удержаны, а не идут с адреса сервера",
    "A 8.8.8.8 from 10.23.45.2 dev xray0" in out and all(HELD.search(ln) for ln in re.findall("MID .*", out))
    and "MID" in out and "B 8.8.8.8 from 10.23.45.2 dev xray0" in out, out)
fresh()
out = run(XR + BLOCK + '''xray_up >/dev/null; eval "$(declare -f socks_probe | sed '1s/socks_probe/sp0/')"
socks_probe() { echo 000; return 1; }; xray_restart; echo "rc=$?"; [[ -f "$XRAY_STATE" ]] && echo STATE
systemctl is-enabled awg-xray.service && echo BOOT; echo "F $(g)"
socks_probe() { sp0 "$@"; }; tunfail_guard_run >/dev/null; echo "$(( $(date +%s) - 400 ))" > "$TUNFAIL_RUN-xray"; touch -d "-400 sec" "$TUNFAIL_RUN-xray"
tunfail_guard_run; echo "REVIVE $(grep -c "restart.*xray" "$CALLS")"''')
chk("Xray не поднялся при перезапуске — остаётся включённым и в автозапуске, клиенты удержаны, сторож пробует вернуть",
    "STATE" in out and "BOOT" in out and HELD.search(re.search("F .*", out).group(0)) and "REVIVE 0" not in out, out)
fresh()
out = run(XR + '''socks_probe() { echo 000; return 1; }; xray_up; [[ -f "$XRAY_STATE" ]] && echo STATE; echo "N $(g)"''')
chk("Xray не поднялся при первом включении — не включён, клиенты напрямую", "STATE" not in out and VIA0 in out, out)
fresh()
out = run(BLOCK + '''iface_egress_ip() { echo "MID $(g)" >&2; echo 1.2.3.4; }
warp_up >/dev/null 2>&1; echo "A $(g)"; systemctl is-enabled awg-warp.service && echo BOOT
eval "$(declare -f warp_wg_bringup | sed '1s/warp_wg_bringup/wb0/')"; warp_wg_bringup() { echo "MID $(g)" >&2; wb0; }
warp_restart; echo "B $(g)"''')
chk("WARP: перезапуск клиентов не отпускает",
    "A 8.8.8.8 from 10.23.45.2 dev warp0" in out and "B 8.8.8.8 from 10.23.45.2 dev warp0" in out
    and "MID" in out and VIA0 not in out, out)

print("── Два включённых туннеля ──")
fresh()
out = run(XR + '''warp_up >/dev/null; warp_failover; xray_up >/dev/null; ls "$WARP_STATE"; paste -sd' ' "$ACTIVE.enabled"''')
chk("WARP упал, включили Xray — WARP выключен совсем: после перезагрузки поднимется один Xray",
    "awg-xray.service" in out and "awg-warp.service" not in out and "No such file" in out, out)
fresh()
out = run('''warp_usque_possible() { :; }; warp_wg_possible() { :; }; USQUE_BIN="$WARP_DIR/usque"; USQUE_SYSCTL="$WARP_DIR/sysctl"
warp_usque_install() { mkdir -p "$USQUE_DIR"; echo '{}' > "$USQUE_CONF"; printf '#!/bin/bash\\n' > "$USQUE_BIN"; chmod +x "$USQUE_BIN"; }; warp_usque_install
warp_up >/dev/null; warp_failover; warp_set_backend usque; paste -sd' ' "$ACTIVE.enabled"''')
last = out.strip().splitlines()[-1]
chk("бэкенд WARP сменили, пока он лежал, — прежней службы в автозапуске нет", "awg-warp.service" not in last, out)
fresh()
out = run('''echo usque > "$WARP_BACKEND_FILE"; echo active > "$WARP_STATE"; echo 10.23.45.2 > "$WARP_PEERS"; warp_wg_bringup
touch "$CALLS.noping"; for i in 1 2 3; do ( warp_health_run ); done; warp_is_up && echo STILL; cat "$WARP_HEALTH_LOG"''')
chk("warp0 от другого бэкенда при сбое убирается — сторож не ходит по кругу", "FAILOVER" in out and "STILL" not in out, out)
fresh()
out = run('''echo 10.23.45.2 > "$WARP_PEERS"; warp_wg_bringup; echo active > "$WARP_STATE"; echo 2 > "$WARP_HEALTH_FAILS"; touch "$CALLS.noping" "$WARP_AUTOPILOT"
_warp_autopilot() { rm -f "$CALLS.noping"; warp_down quiet; return 0; }
( warp_health_run ); warp_is_up && echo UP; echo "N $(g)"''')
chk("WARP выключили, пока автопилот искал узел, — обратно он не включается", "UP" not in out and VIA0 in out, out)

print("── Списки клиентов и удержание ──")
fresh()
out = run(BLOCK + '''printf '10.23.45.2\\n10.23.45.3\\n' > "$WARP_PEERS"; warp_wg_bringup; echo active > "$WARP_STATE"; rt_fail_route 200; warp_failover
echo "H $(g 10.23.45.3)"; tunnel_client warp bob off >/dev/null; echo "O $(g 10.23.45.3)"; echo "K $(g 10.23.45.2)"''')
chk("«блокировать», WARP лежит: снятый с него клиент сразу с интернетом, остальные ждут",
    HELD.search(re.search("H .*", out).group(0)) and VIA0 in re.search("O .*", out).group(0)
    and HELD.search(re.search("K .*", out).group(0)), out)
fresh()
out = run('''echo 10.23.45.2 > "$WARP_PEERS"; warp_wg_bringup; echo active > "$WARP_STATE"; _tunfail_need && echo NEED; networkd_keep_rules; cat "$NETWORKD_DROPIN"
echo "10.23.45.2|x" > "$EXITS_PEERS"; exits_state_set state active mode peers balancer ecmp single_exit de order nl
tunnels_panic_reset quiet; paste -sd' ' "$EXITS_STATE"''')
chk("сторож нужен и в режиме «напрямую»; systemd-networkd велено не трогать чужие правила",
    "NEED" in out and "ManageForeignRoutingPolicyRules=no" in out and "ManageForeignRoutes=no" in out, out)
chk("аварийный сброс выключает exit-ноды, но их настройки остаются",
    "inactive mode=peers balancer=ecmp single_exit=de order=nl" in out, out)
NODES = 'for n in de nl; do echo x > "$AWG_DIR/awg-exit-$n.conf"; done; '
fresh()
out = run(NODES + '''exits_state_set state active mode all; ( exits_routing_run start ); echo "rc=$?"; echo "$EXITS_UNIT" > "$ACTIVE.failed"
for n in de nl; do ip link add awg-exit-$n; done; ( exits_routing_run health ); grep "no-block start" "$CALLS"''')
chk("exit-ноды поднялись позже службы маршрутов — сторож её запускает", "rc=1" in out and "start awg-exits-routing" in out, out)
fresh()
out = run(NODES + '''ip link add awg-exit-de; exits_state_set state active mode all; ( exits_routing_run refresh )
sleep() { echo WAIT; }; ( exits_routing_run refresh ); g; exits_node_add off /dev/null; exits_node_add shared /dev/null''')
chk("одна нода не поднята — обновление маршрутов её не ждёт", "WAIT" not in out and "dev awg-exit-de" in out, out)
chk("имена нод off и shared запрещены", "de.conf" not in out and out.count("×") == 2, out)

print("── Сторожа блок-листов, файрвол ──")
wd = 'mkdir -p "$VKBLOCK_DIR"; echo ON=1 > "$VKBLOCK_CONF"; : > "$CALLS"; '
fresh()
out = run(wd + 'rm -f "$VKBLOCK_DIR/heal"; vkblock_watchdog; echo "NEW=$(grep -c "enable awg2-vkblock" "$CALLS")"; '
          'touch -d "-20 min" "$VKBLOCK_CONF"; vkblock_watchdog; echo "OLD=$(grep -c "enable awg2-vkblock" "$CALLS")"; '
          'ls "' + ROOT + '/units" | grep vkblock; : > "$CALLS"; vkblock_watchdog; echo "AGAIN=$(grep -c enable "$CALLS")"')
chk("включение оборвалось до автозапуска — сторож доделывает (но не мешает идущему включению)",
    "NEW=0" in out and "OLD=1" in out and "awg2-vkblock.service" in out and "AGAIN=0" in out, out)
out = run('need_cmds() { :; }; server_exists() { :; }; for f in antiscan vkblock rudirect; do eval "_${f}_emit() { return 1; }"; ${f}_enable >/dev/null 2>&1; ${f}_on && echo "ON $f"; done; echo END')
chk("служба не записалась — функция не числится включённой", out.strip() == "END", out)
SSH = os.path.join(TMP, "proc")
for pid, title in (("1", "sshd: root [priv]"), ("2", "sshd: root [net]"), ("3", "sshd: alice [priv]"), ("4", "sshd: alice@pts/0"),
                   ("5", "sshd-session: root@notty"), ("6", "sshd-auth: root [net]")):
    os.makedirs(os.path.join(SSH, pid))
    open(os.path.join(SSH, pid, "cmdline"), "w").write(title + "\0")
out = run(f'ANTISCAN_PROC="{SSH}"; unset SSH_CONNECTION; ' + r'''
ss() { l() { echo "0 0 203.0.113.10:22 $1:5000 users:(($2))"; }
  l 198.51.100.1 '"sshd",pid=1,fd=4),("sshd",pid=2,fd=4'; l 198.51.100.3 '"sshd",pid=3,fd=4),("sshd",pid=4,fd=4'
  l "[::ffff:198.51.100.5]" '"sshd-session",pid=5,fd=4'; l 198.51.100.6 '"sshd-auth",pid=6,fd=4'; l 198.51.100.9 '"sshd",pid=99,fd=4'; l 198.51.100.7 '"nginx",pid=1,fd=4'; }
_antiscan_ssh_peers | paste -sd' ' ''')
chk("антисканер: исключение — только вошедшие по SSH (и те, про кого не узнать), подбирающий пароль — нет",
    out.strip() == "198.51.100.3 198.51.100.5 198.51.100.9", out)
out = run('''{ echo "[Interface]"; _postup_lines 10.23.45.0/24 eth0; } > "$SERVER_CONF"; grep -c "169.254.0.0/16" "$SERVER_CONF"; py conf-hooks "$SERVER_CONF" check
sed -i 's#; iptables -t mangle .*169.254.*##' "$SERVER_CONF"; cp "$SERVER_CONF" "$SERVER_CONF.old"; conf_meta_sync && conf_meta_sync && echo SYNC
grep -c "169.254.0.0/16" "$SERVER_CONF"; { echo "[Interface]"; _postup_lines 10.23.45.0/24 eth0; } | cmp - "$SERVER_CONF" && echo SAME
printf '[Interface]\\nPostUp = my-script\\n' > "$SERVER_CONF"; conf_meta_sync || echo OWN; cat "$SERVER_CONF"; rm -f "$SERVER_CONF.old"''')
chk("метаданные хостера закрыты клиентам: новый awg0.conf, дописывается в прежний, чужие хуки не трогаются, бэкап их принимает",
    out.split("\n")[0] == "2" and "SYNC\n2\nSAME\nOWN\n[Interface]\nPostUp = my-script" in out, out)
out = run('''L="$WARP_HEALTH_LOG"; python3 -c 'print("\\n".join("строка %d" % i for i in range(300000)))' > "$L"; i=$(stat -c %i "$L"); logs_trim
echo "size=$(stat -c %s "$L") same=$([[ $(stat -c %i "$L") == "$i" ]] && echo 1) $(tail -1 "$L") | $(head -1 "$L")"; logs_trim; stat -c %s "$L"; rm -f "$L"''')
m = re.search(r"size=(\d+) same=1 строка 299999 \| строка \d+\n(\d+)", out)
chk("журнал сторожа больше 2 МБ — остаётся хвост 512 КБ, в том же файле", m and 400000 < int(m[1]) <= 524288 and m[1] == m[2], out)

print("── Шифрованный DNS: службы ──")
out = run('_dns_emit_helpers; cat "' + ROOT + '/units/awg-dns-persist.service"; grep -c "for i in \\$(seq" "$DNS_PERSIST_SCRIPT"')
chk("перехват DNS ставится до подъёма awg0 и его не ждёт",
    "Before=awg-quick@awg0.service" in out and "After=awg-quick" not in out and out.strip().endswith("\n0"), out)
out = run('_tunfail_emit; cat "' + ROOT + '/units/awg2-tunfail.service"')
chk("«блокировать» после перезагрузки — тоже до awg0", "Before=awg-quick@awg0.service" in out, out)

print("── Обфускатор из бэкапа ──")
B = os.path.join(TMP, "wb")
os.makedirs(os.path.join(B))
with open(os.path.join(B, "state"), "w") as f:
    f.write("PORT=40000\nWG_PORT=40001\nKEY=abc\nNET=10.77.1.0/24\nENDPOINT=203.0.113.5\nSERVER_PUB=x\nIPV6=1\nNET6=fd12:3456:789a:1::/64\n")
with open(os.path.join(B, "wgobf0.conf"), "w") as f:
    f.write("[Interface]\nAddress = 10.77.1.1/24, fd12:3456:789a:1::1/64\n\n[Peer]\n# client=a\nAllowedIPs = 10.77.1.2/32, fd12:3456:789a:1::2/128\n")
WR = (f'_wgobf_prepare() {{ :; }}; wgobf_installed() {{ return 1; }}; wgobf_restart() {{ :; }}; _wgobf_ufw_open_all() {{ :; }}; ufw_forward_accept() {{ :; }}; '
      f'server_country() {{ :; }}; wgobf_restore "{B}" "{B}"; cat "$WGOBF_STATE" "$WGOBF_WG_CONF"')
out = run('rublock_on() { return 0; }; ' + WR)
chk("IPv6 обфускатора из бэкапа при «РФ мимо VPN» выключается: по IPv6 клиенты обходили бы его",
    "IPV6=1" not in out and "AllowedIPs = 10.77.1.2/32\n" in out and "Address = 10.77.1.1/24\n" in out and "выключен" in out, out)
out = run('wgobf_ipv6_why() { return 0; }; ' + WR)
chk("…а где он работает — остаётся", "IPV6=1" in out and "fd12:3456:789a:1::2/128" in out, out)

print("── Подписка Xray: включённый сам не выключается ──")
SUB = (f'link() {{ echo "vless://{ID}@$1.example.com:443?security=tls&type=tcp#$1"; }}; ' + """
export XRAY_CONF; _xsub_fetch() { cat "$RT_DIR/body" > "$3/body"; : > "$3/headers"; }; _xsub_url_ok() { return 0; }
socks_probe() { local b; b=$(cat "$RT_DIR/bad" 2>/dev/null); [[ -z "$b" ]] || ! grep -q "$b" "$XRAY_CONF" || { echo 000; return 1; }; }
py xray-default "$XRAY_CONF"; { link s1; link s2; } > "$RT_DIR/body"; : > "$LOG_FILE"
due() { _xsub_set CHECKED=1 UPDATED=1; : > "$CALLS"; }
st() { echo "$1 state=$([[ -f "$XRAY_STATE" ]] && echo on) boot=$(systemctl is-enabled awg-xray.service && systemctl is-enabled awg-xray-routing.service && echo on) fail=$(xray_fail) reject=$(_xsub_get REJECT) $(g)"; }
_xsub_set URL=https://sub.example.net/x; _xray_sub_sync https://sub.example.net/x 0 saved >/dev/null; xray_up >/dev/null; st START
""")
line = lambda k: re.search("^%s .*" % k, out, re.M).group(0) if re.search("^%s .*" % k, out, re.M) else ""  # noqa: E731
for mode, name in ((BLOCK, "«блокировать»"), ('rm -f "$TUNFAIL_CONF"; ', "«напрямую»")):
    fresh()
    out = run(mode + SUB + """
{ link s3; link s1; } > "$RT_DIR/body"; echo example.com > "$RT_DIR/bad"; due; xray_sub_update auto; st LOST
xray_status | grep Причина; api_main status | grep -o '"xray_why": *"[^"]*"'; grep "xray:" "$LOG_FILE" | sed 's/^/LOG /'
( _XF_DONE=; api_main tunnels status | grep -oE '"xray_failed": *[a-z]+' ); ( api_main xray status | grep -oE '"(up|enabled)": *[a-z]+' | paste -sd' ' | sed 's/^/XS /' )
echo "# $(g)"; : > "$RT_DIR/bad"; echo 1 > "$TUNFAIL_RUN-xray"; tunfail_guard_run; st BACK
due; xray_sub_update auto >/dev/null; echo "HOUR $(grep -c 'stop.* awg-xray.service' "$CALLS")"
due; _xsub_set REJECTED=1; xray_sub_update auto >/dev/null; st NEW; xray_tags | paste -sd' ' | sed 's/^/TAGS /'
""")
    lost = line("LOST")
    chk("подписка по таймеру, сеть пропала (не проходят ни новые серверы, ни прежние), " + name + " — Xray остаётся "
        "включённым и в автозапуске" + (", клиенты удержаны" if mode == BLOCK else ""),
        "dev xray0" in line("START") and "state=on boot=on fail=notraffic reject=" in lost and "reject= " not in lost
        and bool(HELD.search(lost)) == (mode == BLOCK), out)
    chk("…включён, но лежит — это видно боту и панели (иначе переключатель «выключен» и выключить нечем)",
        '"xray_failed": true' in out.replace('":true', '": true') and re.search(r'^XS .*"up": ?false.*"enabled": ?true', out, re.M), out)
    chk("…причина — в журнале, статусе и api status", "Причина: через выход трафик не идёт" in out and '"xray_why"' in out
        and "остаётся включённым" in " ".join(re.findall("LOG .*", out)) and "оставлены прежние" not in out and "серверы поменялись" in out, out)
    chk("…сеть вернулась — сторож поднимает сам, без человека; тот же список через час его не рвёт, позже — применяется",
        "HOUR 0" in out and "state=on boot=on fail= reject=" in line("BACK") and "dev xray0" in line("BACK") and "dev xray0" in line("NEW")
        and "s3" in line("TAGS"), out)
fresh()
out = run(BLOCK + SUB + """
{ link s3; link s1; } > "$RT_DIR/body"; echo s3.example > "$RT_DIR/bad"; due; xray_sub_update auto >/dev/null; st OLD
due; xray_sub_update auto >/dev/null; echo "N1 $(grep -c 'stop awg-xray.service' "$CALLS")"
{ link s2; link s1; } > "$RT_DIR/body"; due; xray_sub_update auto >/dev/null; echo "N2 $(grep -c 'stop.* awg-xray.service' "$CALLS")"; st ORDER""")
chk("новые серверы не пускают — прежние вернулись, Xray работает, тот же список каждый час не пробуется",
    "state=on boot=on fail= reject=" in line("OLD") and "reject= " not in line("OLD") and "dev xray0" in line("OLD") and "N1 0" in out, out)
chk("поменялся только порядок серверов — туннель не перезапускается", "N2 0" in out and "dev xray0" in line("ORDER"), out)
fresh()
out = run(BLOCK + SUB + """
echo example.com > "$RT_DIR/bad"
for c in 'xray_balancer random' 'xray_main_set "$(xray_tags | tail -1)"' 'xray_del_tag "$(xray_tags | tail -1)"' xray_restart xray_up; do
  said=$(eval "$c" 2>&1); rc=$?; st "C:$c"; echo "RC $rc $(grep -c 'Изменение сохранено' <<< "$said")"; done; rm -f "$XRAY_STATE"; touch "$XRAY_STATE"
xray_down >/dev/null; st OFF; grep "туннель выключен" "$LOG_FILE" | sed 's/^/LOG /'""")
rows = re.findall("^C:.*", out, re.M)
chk("смена балансировщика, выхода по умолчанию, удаление выхода, перезапуск при мёртвых выходах — Xray не выключается",
    len(rows) == 5 and all("state=on boot=on fail=notraffic" in x and HELD.search(x) for x in rows), out)
rcs = re.findall("^RC (\\d+) (\\d+)", out, re.M)
chk("…и это не «готово»: код ошибки, а у смены настроек — «Изменение сохранено, но не поднялся»",
    len(rcs) == 5 and all(c != "0" for c, _ in rcs) and [n for _, n in rcs[:3]] == ["1", "1", "1"], out)
chk("выключил человек — выключен, клиенты напрямую, в журнале видно", "state= boot= fail= " in line("OFF") and VIA0 in line("OFF")
    and "LOG" in out, out)

fresh()
out = run(BLOCK + SUB + """
for c in 'xray_balancer random' 'xray_main_set "$(xray_tags | tail -1)"' 'xray_balancer off'; do
  eval "$c" >/dev/null 2>&1; echo "RC $?"; done""")
chk("рабочий туннель: смена настроек — «готово»", re.findall("^RC (\\d+)", out, re.M) == ["0", "0", "0"], out)
print("── Проба через SOCKS ──")
PROBE = """n=0; sleep() { echo "SLEEP $1" >&2; }; curl() { local u="${!#}" n; n=$(( $(cat "$RT_DIR/n" 2>/dev/null) + 1 )); echo $n > "$RT_DIR/n"
  echo "ASK $u" >> "$RT_DIR/ask"; if (( n >= OKAT )); then printf 204; else printf 000; return 7; fi; }; """
fresh()
out = run(PROBE + "OKAT=4; socks_probe 127.0.0.1:1; echo rc=$?; cat \"$RT_DIR/ask\"")
chk("проба: первые запросы отдали мёртвому выходу (балансировщик, замеров ещё нет) — повторы с паузой, туннель жив",
    "rc=0" in out and out.count("ASK") == 4 and out.count("SLEEP 3") >= 2 and "gstatic" in out and "cloudflare" in out, out)
fresh()
out = run(PROBE + "OKAT=99; why=$(socks_probe 127.0.0.1:1); echo rc=$? why=$why; cat \"$RT_DIR/ask\"")
chk("проба: не ответил ни разу — неудача с кодом, пять попыток", "rc=1 why=000" in out and out.count("ASK") == 5, out)
fresh()
out = run(XR + 'xray_up >/dev/null; cat "$XRS"')
lim = [int(x) for x in re.findall(r'"(\d+) --socks5', out)]
chk("проба вшита в службу маршрутов; вместе с паузами укладывается в 40 с «api xray probe»", len(lim) == 5 and sum(lim) + 4 <= 34
    and "generate_204" in out, lim)

fresh()
out = run('''curl() {
  echo "ARGS:$*" >> "$RT_DIR/curl_args"
  cat >> "$RT_DIR/curl_stdin"
  printf 204
}
socks_probe 'user:pass@127.0.0.1:1'
echo "RC=$?"
echo "---ARGS---"
cat "$RT_DIR/curl_args"
echo "---STDIN---"
cat "$RT_DIR/curl_stdin"
''')
chk("socks_probe: с авторизацией передаёт proxy через --config -, не в аргументах",
    "RC=0" in out and "--config -" in out and "user:pass@" not in out.split("---STDIN---")[0]
    and 'proxy = "socks5h://user:pass@127.0.0.1:1"' in out.split("---STDIN---")[1], out)

fresh()
out = run('''
rm -f "$T2S_PEERS"
echo "OLD:$(_tunfail_want t2s)"
mkdir -p "$T2S_DIR"
printf '10.23.45.2\\n' > "$T2S_PEERS"
echo "NEW:$(_tunfail_want t2s)"
rm -f "$T2S_PEERS"
''')
chk("_tunfail_want t2s: без peers.list — вся подсеть, с peers.list — только выбранные",
    "OLD:10.23.45.0/24 100" in out and "NEW:10.23.45.2 100" in out, out)

summary()
