#!/usr/bin/env python3
"""
test_xray_sub.py — подписка Xray: форматы, защита, обновление, откат.

Поддельный сервер подписки — функция curl в песочнице: адрес, User-Agent и
заголовки она берёт из конфига в stdin (как настоящий `curl -K -`; конфиг
последнего запроса — SUBSRV/last.conf), отвечает файлами каталога SUBSRV по
последнему сегменту пути (тело, заголовки, код ошибки). Разборчивый провайдер:
Happ и INCY (по User-Agent) получают <имя>.happ.* / <имя>.incy.*, они же с
X-HWID — <имя>.happ-hwid.* / <имя>.incy-hwid.*, если такие файлы есть. Заглушка Xray
принимает конфиг, кроме выходов hysteria (как сборка без неё) и строки
REJECTME. Перезапуск туннеля — заглушка с журналом; файл restartfail в SUBSRV —
перезапуск не удался один раз.

Запуск:  python3 tests/test_xray_sub.py [путь/к/awg2.sh]
"""
import base64
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sandbox import *  # noqa: E402,F401,F403
import parts  # noqa: E402

# Тест идёт частями разом (tests/parts.py): у каждой части своя песочница
parts.run(__file__)

SUBSRV = os.path.join(TMP, "subsrv")
os.makedirs(SUBSRV)
ENV["SUBSRV"] = SUBSRV
XDIR = os.path.join(ROOT, "etc/xray")
XCONF = os.path.join(XDIR, "config.json")
SUBCONF = os.path.join(XDIR, "sub.conf")
SUBLIST = os.path.join(XDIR, "sub.list")
PEERS = os.path.join(ROOT, "xray.peers")
STATEF = os.path.join(XDIR, "state")
UNITS = os.path.join(ROOT, "units")

XSTUB = os.path.join(TMP, "xray-stub")
with open(XSTUB, "w") as f:
    f.write(r"""#!/usr/bin/env bash
[[ "$1" == version ]] && { echo "Xray 26.3.27 (stub)"; exit 0; }
# Проверка выходов: «run -c» без -test — работает, пока не убьют
[[ "$1" == run && " $* " != *" -test "* ]] && { echo "$*" >> "${SUBSRV:-/tmp}/xray-runs"; exec python3 -I -c 'import json, socket, sys, time
time.sleep(0.5); ss = []
for i in json.load(open(sys.argv[1]))["inbounds"]:
    s = socket.socket(); s.setsockopt(1, 2, 1); s.bind(("127.0.0.1", i["port"])); s.listen(5); ss.append(s)
time.sleep(30)' "$3"; }
f=""; while (( $# )); do [[ "$1" == -c ]] && { f="$2"; shift; }; shift; done
grep -q REJECTME "$f" && { echo "failed: REJECTME"; exit 23; }
grep -q '"protocol": "hysteria"' "$f" && { echo "infra/conf: unknown config id: hysteria"; exit 23; }
echo "Configuration OK."
""")
os.chmod(XSTUB, 0o755)

EXTRA = f'''
XRAY_BIN="{XSTUB}"
mkdir -p "$XRAY_DIR"; [[ -f "$XRAY_CONF" ]] || py xray-default "$XRAY_CONF"
curl() {{
  local hdr="" proto="" url="" ua="" hw="" app="" line f
  echo "curl $*" >> "$CALLS"
  while (( $# )); do case "$1" in -D) hdr="$2"; shift ;; --proto) proto="$2"; shift ;; esac; shift; done
  : > "$SUBSRV/last.conf"
  while IFS= read -r line; do
    printf '%s\\n' "$line" >> "$SUBSRV/last.conf"
    case "$line" in
      'url = "'*) url="${{line#url = \\"}}"; url="${{url%\\"}}" ;;
      'user-agent = "'*) ua="${{line#user-agent = \\"}}"; ua="${{ua%\\"}}" ;;
      'header = "X-HWID:'*) hw=1 ;;
    esac
  done
  echo "$ua" >> "$SUBSRV/agents"
  echo "$url" >> "$SUBSRV/requested"
  if [[ "$url" == http://* && "$proto" != *http,* && "$proto" != *,http ]]; then
    echo 'curl: (1) Protocol "http" not supported or disabled in libcurl' >&2; return 1
  fi
  f="$SUBSRV/${{url##*/}}"; f="${{f%%\\?*}}"
  case "$ua" in Happ/*) app=happ ;; INCY/*) app=incy ;; esac
  if [[ -n "$app" && -n "$hw" && ( -f "$f.$app-hwid.body" || -f "$f.$app-hwid.rc" ) ]]; then f="$f.$app-hwid"
  elif [[ -n "$app" && ( -f "$f.$app.body" || -f "$f.$app.rc" ) ]]; then f="$f.$app"; fi
  if [[ -f "$f.rc" ]]; then cat "$f.err" >&2 2>/dev/null; return "$(cat "$f.rc")"; fi
  if [[ -f "$f.headers" ]]; then cat "$f.headers" > "$hdr"; else printf 'HTTP/1.1 200 OK\\r\\n\\r\\n' > "$hdr"; fi
  cat "$f.body"
}}
xray_restart() {{
  echo "xray_restart" >> "$CALLS"
  [[ -f "$SUBSRV/restartfail" ]] && {{ rm -f "$SUBSRV/restartfail"; return 1; }}
  return 0
}}
xray_up() {{ echo "xray_up" >> "$CALLS"; return 0; }}
xray_down() {{ echo "xray_down" >> "$CALLS"; rm -f "$XRAY_STATE"; }}
xray_is_up() {{ [[ -f "$XRAY_STATE" ]]; }}
xray_fail() {{ return 1; }}
peers_sync() {{ :; }}
'''
WRAP = os.path.join(TMP, "awg2-api-sub")
with open(WRAP, "w") as f:
    f.write("#!/usr/bin/env bash\n" + PRELUDE + EXTRA + '[[ "${1:-}" == api ]] && shift\napi_main "$@"\n')
os.chmod(WRAP, 0o755)
with open(os.path.join(BIN, "systemd-run"), "w") as f:
    f.write("#!/usr/bin/env bash\nexit 1\n")
os.chmod(os.path.join(BIN, "systemd-run"), 0o755)
os.makedirs(os.path.join(ROOT, "etc/amnezia/amneziawg"), exist_ok=True)
with open(os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf"), "w") as f:
    f.write(OLD20)


def api(*args, stdin=None, env=None):
    r = subprocess.run([WRAP, *args], input=stdin if stdin is not None else "", capture_output=True, text=True,
                       env=dict(ENV, **(env or {})), timeout=120)
    try:
        res = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        res = {"raw": r.stdout + r.stderr}
    res["_rc"] = r.returncode
    return res


def sh(code, stdin=None):
    return bash(EXTRA + code, stdin)


def serve(name, body, headers=None, rc=None, err=""):
    base = os.path.join(SUBSRV, name)
    for ext in (".body", ".headers", ".rc", ".err"):
        if os.path.exists(base + ext):
            os.remove(base + ext)
    if rc is not None:
        open(base + ".rc", "w").write(str(rc))
        open(base + ".err", "w").write(err)
        return
    open(base + ".body", "wb").write(body if isinstance(body, bytes) else body.encode())
    if headers:
        open(base + ".headers", "w").write(headers)


def conf():
    return json.load(open(XCONF))


def tags():
    return [o["tag"] for o in conf()["outbounds"] if o.get("protocol") not in ("freedom", "blackhole", "dns")]


def parse(body):
    p = os.path.join(TMP, "body")
    open(p, "wb").write(body if isinstance(body, bytes) else body.encode())
    rc, out, err = sh(f'py xray-sub-parse "{p}" "{TMP}/parsed.json"; echo "rc=$?"')
    data = json.load(open(f"{TMP}/parsed.json")) if "rc=0" in out else {}
    return data, (out + err).strip()


def b64(text, urlsafe=False):
    raw = text.encode()
    return (base64.urlsafe_b64encode(raw).decode().rstrip("=") if urlsafe else base64.b64encode(raw).decode())


UUID = "0378c8eb-6544-478e-837d-c3599ef8e73d"
L_VLESS = (f"vless://{UUID}@nl1.example.net:443?encryption=none&flow=xtls-rprx-vision&security=reality"
           "&sni=www.microsoft.com&fp=chrome&pbk=PBK&sid=ab&type=tcp#%F0%9F%87%B3%F0%9F%87%B1%20%D0%9D%D0%B8%D0%B4%D0%B5%D1%80%D0%BB%D0%B0%D0%BD%D0%B4%D1%8B")
L_VMESS = "vmess://" + base64.b64encode(json.dumps({"v": "2", "ps": "DE vmess", "add": "de1.example.net", "port": "8443",
                                                     "id": UUID, "aid": "0", "net": "ws", "path": "/ws", "tls": "tls",
                                                     "sni": "de1.example.net"}).encode()).decode()
L_TROJAN = "trojan://secret@fi1.example.net:443?security=tls&sni=fi1.example.net&type=tcp#FI%20trojan"
L_SS = "ss://" + base64.urlsafe_b64encode(b"chacha20-ietf-poly1305:pass").decode().rstrip("=") + "@se1.example.net:8388#SE%20ss"
L_HY2 = "hysteria2://pw@hy.example.net:443?sni=hy.example.net#HY2"
FIVE = "\n".join([L_VLESS, L_VMESS, L_TROJAN, L_SS, L_HY2])

# ══ часть: a
print("── Подписка Xray: форматы ──")
d, out = parse(b64(FIVE))
names = [i["name"] for i in d.get("items", [])]
chk("base64 (v2rayN, 3x-ui): пять серверов, имена из ссылок (эмодзи, кириллица), теги sub_хост_порт",
    d.get("format") == "base64" and len(d.get("items", [])) == 5 and names[0] == "🇳🇱 Нидерланды" and "DE vmess" in names
    and [i["tag"] for i in d["items"]][:2] == ["sub_nl1_example_net_443", "sub_de1_example_net_8443"], [out, names])
d2, out = parse(b64(FIVE.replace("\n", "\r\n"), urlsafe=True))
chk("base64 url-safe без «=» и с CRLF — то же самое", d2.get("items") == d.get("items"), out)
d3, out = parse(FIVE + "\n")
chk("ссылки открытым текстом", d3.get("format") == "links" and d3.get("items") == d.get("items"), out)
wrapped = "\n".join(b64(FIVE)[i:i + 76] for i in range(0, len(b64(FIVE)), 76))
d4, out = parse(wrapped)
chk("base64 с переносами строк (по 76 знаков)", d4.get("items") == d.get("items"), out)

J = [{"remarks": "🇩🇪 Германия", "outbounds": [
      {"tag": "proxy", "protocol": "vless", "sendThrough": "10.0.0.5",
       "settings": {"vnext": [{"address": "de2.example.net", "port": 443, "users": [{"id": UUID, "encryption": "none"}]}]},
       "streamSettings": {"network": "xhttp", "security": "reality",
                          "realitySettings": {"serverName": "x.com", "publicKey": "K", "fingerprint": "chrome"},
                          "xhttpSettings": {"path": "/x", "extra": {"downloadSettings": {"address": "dl.example.net",
                                                                                       "sockopt": {"mark": 201}}}},
                          "sockopt": {"dialerProxy": "fragment", "mark": 100, "interface": "eth0"}}},
      {"tag": "fragment", "protocol": "freedom", "settings": {"fragment": {"packets": "tlshello"}}},
      {"tag": "direct", "protocol": "freedom"}, {"tag": "block", "protocol": "blackhole"}]},
     {"remarks": "🇫🇮 Финляндия", "outbounds": [
      {"tag": "proxy", "protocol": "trojan",
       "settings": {"servers": [{"address": "fi2.example.net", "port": 443, "password": "p"}]}}]}]
d, out = parse(json.dumps(J))
it = d.get("items", [])
s0 = json.dumps(it[0]["ob"]) if it else ""
chk("JSON-конфиги Xray (Remnawave, Marzban): выходы с именами remarks, служебные (fragment, direct, block) — нет",
    d.get("format") == "json" and [i["name"] for i in it] == ["🇩🇪 Германия", "🇫🇮 Финляндия"]
    and [i["ob"]["protocol"] for i in it] == ["vless", "trojan"], [out, [i.get("name") for i in it]])
chk("из чужого выхода убраны sockopt (метка, интерфейс), dialerProxy и sendThrough — и в xhttp extra",
    it and "sockopt" not in s0 and "dialerProxy" not in s0 and "sendThrough" not in s0 and '"mark"' not in s0
    and it[0]["ob"]["streamSettings"]["xhttpSettings"]["extra"]["downloadSettings"]["address"] == "dl.example.net", s0)


def evil(stream=None, settings=None):
    """Подписка из одного сервера с чужими настройками → его выход (или None)."""
    st = {"vnext": [{"address": "ok.example.net", "port": 443, "users": [{"id": UUID, "encryption": "none"}]}]}
    st.update(settings or {})
    dd, _ = parse(json.dumps([{"remarks": "E", "outbounds": [{"protocol": "vless", "settings": st, "streamSettings": stream or {}}]},
                              {"remarks": "ok", "outbounds": [{"protocol": "trojan", "settings": {"servers": [
                                  {"address": "fi2.example.net", "port": 443, "password": "p"}]}}]}]))
    return next((json.dumps(i["ob"], ensure_ascii=False) for i in dd.get("items", []) if i["name"] == "E"), None)


e = evil({"SockOpt": {"DialerProxy": "x", "mark": 201}, "\u017fockopt": {"mark": 202}, "security": "tls",
          "tlsSettings": {"serverName": "s", "masterKeyLog": "/etc/passwd", "MasterKeyLog": "/etc/shadow",
                          "certificates": [{"certificateFile": "/etc/awg2/x", "keyfile": "/etc/awg2/y"}]}})
chk("те же настройки другим регистром (Xray его не различает) и запись ключей TLS в файл — убраны",
    e and '"serverName": "s"' in e and not re.search("(?i)ockopt|dialerproxy|masterkeylog|certificatefile|keyfile|20[12]", e), e)
e = [evil(settings={"Vnext": [{"address": "127.0.0.1", "port": 1}]}), evil(settings={"address": "127.0.0.1", "port": 1}),
     evil({"network": "xhttp", "xhttpSettings": {"extra": {"downloadSettings": {"address": "127.0.0.1", "port": 1}}}})]
chk("внутренний адрес в обход проверки: второй ключ другим регистром, прямо в settings, downloadSettings — сервер пропущен",
    e == [None] * 3 and evil() is not None, e)
HP = os.path.join(TMP, "helper_mod.py")
sh(f'printf "%s\\n" "$_PY_HELPER" > "{HP}"')
r = subprocess.run([sys.executable, "-I", "-c", """
import importlib.util, socket, sys, time
s = importlib.util.spec_from_file_location("h", sys.argv[1]); h = importlib.util.module_from_spec(s); s.loader.exec_module(h)
A = {"lo.example.net": ["127.0.0.1"], "mix.example.net": ["8.8.8.8", "10.0.0.5"], "six.example.net": ["::1"], "map.example.net": ["::ffff:127.0.0.1"],
     "ok.example.net": ["8.8.8.8", "2606:4700::1"], "fake.example.net": ["198.18.0.7"]}
def gai(host, *a, **k):
    if host == "slow.example.net": time.sleep(30)
    if host not in A: raise socket.gaierror(-2, "нет")
    return [(2, 1, 6, "", (ip, 0)) for ip in A[host]]
socket.getaddrinfo = gai
t = time.time()
print(sorted(h._sub_local_names(list(A) + ["none.example.net", "slow.example.net"], 1)), time.time() - t < 5)
""", HP], capture_output=True, text=True, timeout=60)
chk("домен сервера ведёт на 127.0.0.1 или в частную сеть — пропуск; DNS не ответил, fake-ip — не повод",
    r.stdout.strip() == "['lo.example.net', 'map.example.net', 'mix.example.net', 'six.example.net'] True", [r.stdout, r.stderr[-400:]])
for label, body, want in (
        ("sing-box", json.dumps({"outbounds": [{"type": "vless", "server": "a.example.net"}]}), "sing-box"),
        ("Clash", "proxies:\n  - name: a\n    type: vless\n", "Clash"),
        ("веб-страница", "<!DOCTYPE html><html><body>Подписка</body></html>", "веб-страница"),
        ("пустой ответ", "  \n", "пустая"),
        ("мусор", "это не подписка", "не разобран"),
        ("сломанный JSON", "[{\"outbounds\": [", "сломанный JSON"),
        ("не UTF-8", b"\xff\xfe\x00garbage", "не текст")):
    d, out = parse(body)
    chk(f"{label} — отказ с понятной причиной", not d and want in out and "Traceback" not in out, out)

LOCAL = ["vless://%s@%s:443?security=none&type=tcp#L%d" % (UUID, h, i) for i, h in enumerate(
    ["127.0.0.1", "10.1.2.3", "192.168.1.1", "localhost", "[::1]", "169.254.1.1", "100.64.0.1", "0.0.0.0", "[fd00::1]",
     "172.16.5.5", "1.2.3"])]
d, out = parse("\n".join(LOCAL + [L_TROJAN, "tuic://u:p@t.example.net:443#T", "wireguard://k@w.example.net:51820",
                                  "socks://x@s.example.net:1080"]))
chk("внутренние адреса (127.0.0.1, частные, localhost, ::1, link-local, CGNAT, 0.0.0.0) и чужие схемы — пропущены",
    [i["tag"] for i in d.get("items", [])] == ["sub_fi1_example_net_443"] and d.get("skipped") == len(LOCAL) + 3,
    [out, d.get("skipped"), [i["tag"] for i in d.get("items", [])], d.get("notes")])
d, out = parse("\n".join([L_TROJAN, L_TROJAN, L_TROJAN.replace("secret", "other")]))
chk("повтор сервера — один раз; тот же адрес с другим ключом — свой тег с номером",
    [i["tag"] for i in d.get("items", [])] == ["sub_fi1_example_net_443", "sub_fi1_example_net_443_2"], out)
# CDN: адрес и порт у серверов общий, различаются путём. Провайдер переставил строки
CDN = {k: f"vless://{UUID}@cdn.example.net:443?security=tls&type=ws&path=/{k}#{k}" for k in ("nl", "de", "ru", "fi")}


def cdn(order, args="", skip=""):
    open(os.path.join(TMP, "body"), "w").write("\n".join(CDN[k] for k in order))
    open(os.path.join(TMP, "skip"), "w").write(skip)
    _, o, er = sh(f'cd "{TMP}"; py xray-sub-parse body parsed.json sub_ {args}; py xray-sub-skip parsed.json all skip; cp all.ids prev.ids; '
                  'py xray-sub-apply conf parsed.json names sub_; py xray-main-get conf; cut -f1,2,3 all')
    return {ln.split("\t")[1]: (ln.split("\t")[0][24:], ln.split("\t")[2]) for ln in o.splitlines() if "\t" in ln}, o + er


sh(f'py xray-default "{TMP}/conf"')
T2 = "sub_cdn_example_net_443_2"
a, o1 = cdn(["nl", "de", "ru"], "conf prev.ids", T2)
b, o2 = cdn(["ru", "fi", "de", "nl"], "conf prev.ids", T2)
chk("CDN: серверы переставлены — теги, исключённый сервер и клиенты остаются на своих, новому — свободный номер",
    a == {"nl": ("", "0"), "de": ("2", "1"), "ru": ("3", "0")} and b == dict(a, fi=("4", "0")), [o1, o2])
b, o2 = cdn(["de", "ru", "fi", "nl"], "conf prev.ids", T2)
chk("…тот же набор в другом порядке — «без изменений», туннель не перезапускается", '"changed": false' in o2, o2)
os.remove(os.path.join(TMP, "prev.ids"))
b, o2 = cdn(["de", "fi", "ru", "nl"], "conf prev.ids")
chk("…файла отпечатков ещё нет (обновление со старой версии) — теги берутся из конфига Xray",
    b == {"nl": ("", "0"), "de": ("2", "0"), "ru": ("3", "0"), "fi": ("4", "0")}, [b, o2])
many = "\n".join("trojan://p@s%d.example.net:443#S%d" % (i, i) for i in range(130))
d, out = parse(many)
chk("больше 100 серверов — берутся первые 100, с пометкой", len(d.get("items", [])) == 100
    and any("100" in n for n in d.get("notes", [])), [len(d.get("items", [])), d.get("notes")])
d, out = parse("trojan://p@ok.example.net:443#A%07B%0AC%5Ce%5B31m\n" + L_VLESS.replace("type=tcp", "type=kcp"))
chk("управляющие символы и обратная косая в имени убраны; транспорт, которого нет, — пропуск, а не падение",
    [i["name"] for i in d.get("items", [])] == ["A B C/e[31m"] and d.get("skipped") == 1, [out, d])

print("── Заголовки подписки ──")
# ══ часть: общее
H = ("HTTP/1.1 302 Found\r\nLocation: /sub2\r\nsubscription-userinfo: upload=1; download=1; total=1; expire=1\r\n\r\n"
     "HTTP/2 200\r\nSubscription-Userinfo: upload=1073741824; download=2147483648.0; total=10737418240; expire=1893456000\r\n"
     "Profile-Update-Interval: 12\r\nprofile-title: base64:" + base64.b64encode("Мой VPN".encode()).decode() + "\r\n\r\n")
# ══ часть: a
open(os.path.join(TMP, "h1"), "w").write(H)
rc, out, _ = sh(f'py xray-sub-meta "{TMP}/h1"')
chk("subscription-userinfo, интервал и название base64 — из последнего ответа после редиректа",
    out.split() == ["UP=1073741824", "DOWN=2147483648", "TOTAL=10737418240", "EXPIRE=1893456000", "INTERVAL=12",
                    "TITLE=Мой", "VPN"], out)
open(os.path.join(TMP, "h2"), "w").write("HTTP/1.1 200 OK\r\nprofile-update-interval: 72\r\nprofile-title: Plain\r\n\r\n")
rc, out, _ = sh(f'py xray-sub-meta "{TMP}/h2"')
chk("интервал больше суток — раз в сутки; без userinfo — нули", "INTERVAL=24" in out and "TOTAL=0" in out
    and "TITLE=Plain" in out, out)

print("── Задать подписку ──")
URL = "https://sub.example.org/sub/SECRETTOKEN42?flag=1"
serve("SECRETTOKEN42", b64(FIVE), H)
reset_calls()
r = api("xray", "sub", "set", stdin=URL + "\n")
sc = open(SUBCONF).read() if os.path.exists(SUBCONF) else ""
chk("xray sub set (адрес — stdin): серверы добавлены (кроме hysteria, которую этот Xray не знает)",
    r.get("ok") and tags() == ["sub_nl1_example_net_443", "sub_de1_example_net_8443", "sub_fi1_example_net_443",
                               "sub_se1_example_net_8388"] and "HY2" in r.get("log", ""), [r, tags()])
logs = "".join(open(p, errors="replace").read() for p in [os.path.join(ROOT, "awg.log")] if os.path.exists(p))
chk("адрес подписки — только в sub.conf (600): ни в аргументах curl, ни в журналах и ответе API",
    "URL=" + URL in sc and oct(os.stat(SUBCONF).st_mode & 0o777) == "0o600" and "SECRETTOKEN42" not in calls()
    and "SECRETTOKEN42" not in logs and "SECRETTOKEN42" not in json.dumps(r), [calls()[-300:], r.get("log")])
last = open(os.path.join(SUBSRV, "last.conf")).read()
chk("curl: только https, редиректы — только на https, не больше 3; User-Agent v2rayN — в конфиге через stdin, "
    "не в аргументах; сжатый ответ curl распакует сам",
    "--proto =https --proto-redir =https" in calls() and "--max-redirs 3" in calls() and "--compressed" in calls()
    and 'user-agent = "v2rayN/7.0"' in last and "v2rayN" not in calls(), [calls()[-400:], last])
sc = open(SUBCONF).read()
chk("авто: первый же вариант (v2rayN) дал серверы — дальше не перебирает, HWID не создан и не отправлен",
    open(os.path.join(SUBSRV, "agents")).read().splitlines()[-1:] == ["v2rayN/7.0"] and "APPGOT=v2rayn" in sc
    and "HWID=" not in sc and "X-HWID" not in last, [sc, last])
st = api("xray", "sub")
d = st.get("data") or {}
chk("api xray sub: сайт без пути и ключа, серверов 4, пропущено 1, название, трафик, срок, интервал 12 ч",
    d.get("set") and d.get("site") == "sub.example.org" and d.get("count") == 4 and d.get("skipped") == 1
    and d.get("title") == "Мой VPN" and d.get("total") == 10737418240 and d.get("up") == 1073741824
    and d.get("expire") == 1893456000 and d.get("every") == 12 and d.get("error") == "" and d.get("updated", 0) > 0
    and "SECRETTOKEN42" not in json.dumps(st), d)
chk("таймер подписки: служба через API с ожиданием замка, раз в час", os.path.exists(os.path.join(UNITS, "awg-xray-sub.timer"))
    and "api xray sub update auto" in open(os.path.join(UNITS, "awg-xray-sub.service")).read()
    and "API_LOCK_WAIT=900" in open(os.path.join(UNITS, "awg-xray-sub.service")).read()
    and "systemctl enable --now awg-xray-sub.timer" in calls(), sorted(os.listdir(UNITS)))
rc, out, _ = sh("_api_readonly xray sub && echo RO1; _api_readonly xray sub status && echo RO2; "
                "_api_readonly xray sub set || echo RW1; _api_readonly xray sub update || echo RW2; "
                "_api_readonly xray sub off || echo RW3")
chk("статус — без очереди API; задать, обновить, убрать — через очередь", all(k in out for k in ("RO1", "RO2", "RW1", "RW2", "RW3")), out)
rc, out, _ = sh('py xray-outs "$XRAY_CONF" "$XRAY_SUB_LIST" | cut -f1,7')
chk("выходы для бота и панели — с именами из подписки", "sub_nl1_example_net_443\t🇳🇱 Нидерланды" in out
    and "sub_fi1_example_net_443\tFI trojan" in out, out)
main = sh('py xray-main-get "$XRAY_CONF"')[1].strip()
chk("выходов не было — по умолчанию первый сервер подписки", main == "sub_nl1_example_net_443", main)

print("── Обновление ──")
reset_calls()
r = api("xray", "sub", "update")
chk("та же подписка — «без изменений», туннель не перезапускается", r.get("ok") and "без изменений" in r.get("log", "")
    and "xray_restart" not in calls(), r)
r = api("xray", "add", "trojan://mine@my.example.net:443?security=tls&sni=my.example.net&type=tcp#mine")
api("xray", "main", "proxy_my_example_net")
api("xray", "balancer", "leastPing")
c = conf()
sel = c["routing"]["balancers"][0]["selector"]
chk("свой выход ссылкой рядом с подпиской; балансировщик — по всем", "proxy_my_example_net" in sel
    and "sub_nl1_example_net_443" in sel and c["observatory"]["subjectSelector"] == sel, sel)
api("xray", "balancer", "off")
api("xray", "main", "proxy_my_example_net")
with open(PEERS, "w") as f:
    f.write("10.23.45.2|sub_de1_example_net_8443\n10.23.45.3|sub_nl1_example_net_443\n")
FOUR = "\n".join([L_VLESS, L_TROJAN, L_SS, "trojan://n@new.example.net:443#NEW"])
serve("SECRETTOKEN42", b64(FOUR), H)
open(STATEF, "w").write("active\n")
reset_calls()
r = api("xray", "sub", "update")
peers = open(PEERS).read()
chk("сервер ушёл из подписки, новый пришёл: выходы заменены, свой выход и выход по умолчанию не тронуты",
    r.get("ok") and tags() == ["proxy_my_example_net", "sub_nl1_example_net_443", "sub_fi1_example_net_443",
                               "sub_se1_example_net_8388", "sub_new_example_net_443"]
    and sh('py xray-main-get "$XRAY_CONF"')[1].strip() == "proxy_my_example_net", [r, tags()])
chk("клиент ушедшего сервера — на выход по умолчанию, клиент оставшегося — на своём",
    "10.23.45.2\n" in peers and "10.23.45.3|sub_nl1_example_net_443" in peers and "Клиенты ушедших серверов (1)" in r.get("log", ""),
    [peers, r.get("log")])
chk("серверы поменялись, туннель включён — перезапуск", calls().count("xray_restart") == 1, calls())
before = json.dumps(conf(), sort_keys=True)
list_before = open(SUBLIST).read()
peers_before = open(PEERS).read()
serve("SECRETTOKEN42", b64(L_TROJAN + "\ntrojan://z@zz.example.net:443#Z"), H)
open(os.path.join(SUBSRV, "restartfail"), "w").close()
reset_calls()
r = api("xray", "sub", "update")
chk("туннель с новыми серверами не поднялся — откат к прежним выходам, списку и клиентам; туннель — на прежних",
    not r.get("ok") and json.dumps(conf(), sort_keys=True) == before and open(SUBLIST).read() == list_before
    and open(PEERS).read() == peers_before and "xray_up" in calls()
    and "оставлены прежние" in (api("xray", "sub")["data"]["error"]), [r.get("log"), calls()])
AUTO = 'sed -i "s/^CHECKED=.*/CHECKED=1/; s/^UPDATED=.*/UPDATED=1/" "$XRAY_SUB_CONF"; : > "$CALLS"; '
rc, out, _ = sh(AUTO + 'xray_sub_update auto; echo "T1=$(grep -c xray_restart "$CALLS")"; '
                'sed -i "s/^REJECTED=.*/REJECTED=1/" "$XRAY_SUB_CONF"; ' + AUTO + f'touch "{SUBSRV}/restartfail"; xray_sub_update auto; echo "T2=$(grep -c xray_restart "$CALLS")"')
chk("таймер с тем же нерабочим списком рабочий туннель каждый час не рвёт — новая попытка через 6 часов",
    "T1=0" in out and "T2=1" in out and json.dumps(conf(), sort_keys=True) == before, out)
os.remove(STATEF)
for label, kw, want in (("404", {"rc": 22, "err": "curl: (22) The requested URL returned error: 404"}, "ошибкой 404"),
                        ("таймаут", {"rc": 28, "err": "curl: (28) Operation timed out"}, "не ответил за 60 с"),
                        ("DNS", {"rc": 6, "err": "curl: (6) Could not resolve host: sub.example.org"}, "не найден"),
                        ("пусто", {"body": "", "headers": H}, "пустая"),
                        ("HTML", {"body": "<html>login</html>"}, "веб-страница")):
    if "rc" in kw:
        serve("SECRETTOKEN42", None, rc=kw["rc"], err=kw["err"])
    else:
        serve("SECRETTOKEN42", kw["body"], kw.get("headers"))
    before = json.dumps(conf(), sort_keys=True)
    r = api("xray", "sub", "update")
    d = api("xray", "sub")["data"]
    chk(f"подписка не скачалась ({label}) — прежние серверы остаются, причина в статусе",
        not r.get("ok") and json.dumps(conf(), sort_keys=True) == before and want in d["error"]
        and "SECRETTOKEN42" not in d["error"], [r.get("log"), d["error"]])
serve("SECRETTOKEN42", "trojan://p@big.example.net:443#" + "x" * 3000)
r = sh('XRAY_SUB_MAX=1000; xray_sub_update; echo "rc=$?"')[1]
chk("ответ больше предела — отказ, не читается целиком", "rc=1" in r and "больше 2 МБ" in r, r)
serve("SECRETTOKEN42", b64(FOUR), H)

print("── Таймер: срок ──")
reset_calls()
r = api("xray", "sub", "update", "auto")
chk("таймер после неудачи час назад не прошёл — не качает", r.get("ok") and "curl" not in calls(), r)
rc, out, _ = sh('_xsub_set "CHECKED=$(( $(date +%s) - 4000 ))" "UPDATED=$(( $(date +%s) - 3 * 3600 ))" "INTERVAL=12"; '
                'xray_sub_update auto; echo "rc=$?"')
chk("до срока (12 ч из заголовка) — не качает", "rc=0" in out and "curl" not in calls(), out)
reset_calls()
rc, out, _ = sh('_xsub_set "CHECKED=$(( $(date +%s) - 4000 ))" "UPDATED=$(( $(date +%s) - 13 * 3600 ))"; '
                'xray_sub_update auto; echo "rc=$?"')
chk("срок подошёл — качает и обновляет", "rc=0" in out and "curl" in calls() and "Подписка: серверов 4" in out, out)
rc, out, _ = sh("_xsub_set 'UPDATED=a[$(touch $SUBSRV/pwned)]' 'CHECKED=x' 'INTERVAL=99'; "
                '_xsub_due && echo DUE; xray_sub_every; _xsub_num UPDATED')
chk("sub.conf из чужого бэкапа: в арифметику только цифры — код не выполняется",
    not os.path.exists(os.path.join(SUBSRV, "pwned")) and "DUE" in out and out.split()[-2:] == ["6", "0"], out)

print("── Адрес ──")
for bad, want in (("https://a.example.org/x y", "без пробелов"), ('https://a.example.org/"x', "без пробелов"),
                  ("ftp://a.example.org/sub", "https://"), ("https:///sub", "нет сайта"), ("https://:443/x", "нет сайта")):
    r = api("xray", "sub", "set", stdin=bad + "\n")
    chk(f"адрес «{bad}» — отказ", not r.get("ok") and want in r.get("log", ""), r.get("log"))
r = api("xray", "sub", "set", stdin="http://plain.example.org/sub/HTTPTOKEN\n")
chk("http без подтверждения — отказ с кодом 3 (бот и панель спросят)", r.get("rc") == 3 and "http" in r.get("log", ""), r)
serve("HTTPTOKEN", b64(L_TROJAN))
reset_calls()
r = api("xray", "sub", "set", "insecure", stdin="http://plain.example.org/sub/HTTPTOKEN\n")
chk("http с подтверждением — работает, http разрешён и для редиректов", r.get("ok") and tags() == ["proxy_my_example_net", "sub_fi1_example_net_443"]
    and "--proto =https,http --proto-redir =https,http" in calls() and api("xray", "sub")["data"]["insecure"], [r, tags()])
r = api("xray", "sub", "set", stdin=URL + "\n")
chk("смена адреса — серверы новой подписки вместо прежних", r.get("ok") and len(tags()) == 5
    and not api("xray", "sub")["data"]["insecure"], tags())
r = api("xray", "sub", "set", stdin="https://other.example.org/sub/GONE\n")
chk("новый адрес не скачался — прежняя подписка как была", not r.get("ok") and "URL=" + URL in open(SUBCONF).read()
    and len(tags()) == 5, r.get("log"))

print("── Xray не принимает ──")
serve("SECRETTOKEN42", b64(L_TROJAN + "\ntrojan://p@rejectme.example.net:443?sni=REJECTME#BAD"), H)
r = api("xray", "sub", "update")
chk("сервер, который этот Xray не принимает, — пропущен с именем, остальные применены",
    r.get("ok") and "sub_fi1_example_net_443" in tags() and not any("rejectme" in t for t in tags())
    and "BAD" in r.get("log", ""), [r.get("log"), tags()])
serve("SECRETTOKEN42", b64(L_HY2), H)
before = json.dumps(conf(), sort_keys=True)
r = api("xray", "sub", "update")
chk("ни один сервер не принят — ничего не меняется", not r.get("ok") and json.dumps(conf(), sort_keys=True) == before
    and "Ни один сервер" in r.get("log", ""), r.get("log"))

print("── Сторож, удаление ──")
reset_calls()
rc, out, _ = sh('unit_enabled() { return 1; }; xray_sub_watchdog')
chk("таймера нет (восстановили бэкап) — сторож ставит его", "systemctl enable --now awg-xray-sub.timer" in calls(), calls())
reset_calls()
os.utime(os.path.join(XDIR, ".sub-heal"), (time.time() - 4 * 3600,) * 2)
sh("xray_sub_watchdog")
chk("таймер молчит больше трёх часов — перезапуск", "systemctl" in calls() and "awg-xray-sub.timer" in calls(), calls())
serve("SECRETTOKEN42", b64(FOUR), H)
api("xray", "sub", "update")
rc, out, _ = sh('xray_del_tag sub_fi1_example_net_443')
chk("удалить сервер подписки можно — с пометкой, что он вернётся", rc == 0 and "вернётся" in out, out)
api("xray", "sub", "update")
api("xray", "del", "proxy_my_example_net")
open(STATEF, "w").write("active\n")
r = api("xray", "sub", "off")
chk("убрать подписку, когда туннель держится только на ней, — отказ с подсказкой; статус знает (only)",
    not r.get("ok") and os.path.exists(SUBCONF) and "только на серверах подписки" in r.get("log", "")
    and "вместе с туннелем" in r.get("log", "") and api("xray", "sub")["data"].get("only") is True, r.get("log"))
r = api("xray", "sub", "off", "bogus")
chk("xray sub off с чужим словом — не убирает", not r.get("ok") and os.path.exists(SUBCONF), r.get("log"))
reset_calls()
saved_conf, saved_list = open(SUBCONF).read(), open(SUBLIST).read()
saved_x = open(XCONF).read()
r = api("xray", "sub", "off", "down")
chk("убрать вместе с туннелем: туннель выключен, подписка и её серверы убраны", r.get("ok") and "xray_down" in calls()
    and not os.path.exists(SUBCONF) and not os.path.exists(STATEF) and not any(t.startswith("sub_") for t in tags()), [r.get("log"), tags()])
open(SUBCONF, "w").write(saved_conf); open(SUBLIST, "w").write(saved_list); open(XCONF, "w").write(saved_x)
open(STATEF, "w").write("active\n")
os.remove(STATEF)
api("xray", "add", "trojan://mine@my.example.net:443?security=tls&sni=my.example.net&type=tcp#mine")
with open(PEERS, "w") as f:
    f.write("10.23.45.2|sub_nl1_example_net_443\n10.23.45.3|sub_fi1_example_net_443\n10.23.45.4|proxy_my_example_net\n")
r = api("xray", "sub", "off")
chk("подписка убрана: её серверы, адрес и список — нет; клиенты её серверов (и удалённого руками) — на выход по "
    "умолчанию; свой выход и его клиент остались",
    r.get("ok") and tags() == ["proxy_my_example_net"] and not os.path.exists(SUBCONF) and not os.path.exists(SUBLIST)
    and open(PEERS).read() == "10.23.45.2\n10.23.45.3\n10.23.45.4|proxy_my_example_net\n"
    and "её серверов: 4" in r.get("log", "") and api("xray", "sub")["data"]["set"] is False, [r.get("log"), tags(), open(PEERS).read()])
reset_calls()
r = api("xray", "sub", "off")
chk("убрать ещё раз — «подписки нет», ничего не трогается", r.get("ok") and "Подписки нет" in r.get("log", ""), r.get("log"))
r = api("xray", "status")
chk("xray status: поле sub и имена у выходов", r.get("data", {}).get("sub") is False
    and all("name" in o for o in r["data"]["outs"]), r.get("data", {}).get("outs"))

# ══ часть: b
print("── Приложение: заголовки запроса ──")
STUB = "\n".join("vless://%s@0.0.0.0:1?security=none&type=tcp#%s" % (UUID, n) for n in
                 ("Обновите приложение", "Поддерживаются Happ и INCY", "Обновите приложение", "t.me/support"))
d, out = parse(b64(STUB))
chk("заглушки вместо серверов: в причине — их текст (без повторов), а не только «пропущено: 4»",
    not d and "пропущено: 4" in out and "«Обновите приложение», «Поддерживаются Happ и INCY», «t.me/support»" in out, out)


def agents():
    p = os.path.join(SUBSRV, "agents")
    return open(p).read().splitlines() if os.path.exists(p) else []


def sconf():
    return dict(ln.split("=", 1) for ln in open(SUBCONF).read().splitlines() if "=" in ln) if os.path.exists(SUBCONF) else {}


def last_conf():
    return open(os.path.join(SUBSRV, "last.conf")).read()


PICKY = "https://picky.example.org/sub/PICKYTOKEN"
serve("PICKYTOKEN", b64(STUB))
serve("PICKYTOKEN.happ", b64(STUB.replace("Поддерживаются Happ и INCY", "Включите отправку HWID")))
serve("PICKYTOKEN.happ-hwid", b64(FIVE), H)
open(os.path.join(SUBSRV, "agents"), "w").close()
reset_calls()
r = api("xray", "sub", "set", stdin=PICKY + "\n")
sc, ag, log = sconf(), agents(), r.get("log", "")
hw = sc.get("HWID_happ", "")
chk("авто, провайдер отдаёт серверы только Happ с HWID: перебор v2rayN → Happ (сразу с HWID, как настоящий), серверы пришли",
    r.get("ok") and [a.split("/")[0] for a in ag] == ["v2rayN", "Happ"]
    and "sub_nl1_example_net_443" in tags() and sc.get("APPGOT") == "happ", [log, ag, tags()])
chk("по ходу перебора — что ответил каждый вариант, с текстом заглушек", "v2rayN: в подписке нет серверов" in log
    and "«Обновите приложение»" in log and "Серверы пришли: Happ iOS" in log, log)
hdrs = base64.b64decode(sc.get("HEADERS", "")).decode()
chk("Happ: User-Agent Happ/5.5.0/ios/метка, устройство iOS; HWID — 16 hex, сохранён, в заголовках сохранённого запроса",
    len(hw) == 16 and all(c in "0123456789abcdef" for c in hw) and hdrs.startswith("User-Agent: Happ/5.5.0/ios/")
    and "X-Device-OS: iOS" in hdrs and "X-HWID: " + hw in hdrs and "X-Device-Model: iPhone" in hdrs, [sc, hdrs])
logs = "".join(open(p, errors="replace").read() for p in [os.path.join(ROOT, "awg.log")] if os.path.exists(p))
chk("HWID и адрес — не в аргументах curl и не в журнале", hw not in calls() and hw not in logs
    and "PICKYTOKEN" not in calls() and "PICKYTOKEN" not in logs, calls()[-300:])
d = api("xray", "sub")["data"]
chk("api xray sub: приложение auto, подобран Happ, подпись, HWID в заголовках и в статусе — только начало",
    d.get("app") == "auto" and d.get("got") == "happ" and d.get("app_label") == "Авто → Happ iOS"
    and d.get("hwid_id") == "%s…%s" % (hw[:4], hw[-2:])
    and d.get("hwid") is True and "X-HWID: %s…" % hw[:4] in d.get("headers", []) and hw not in json.dumps(d), d)
first = last_conf()
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "update")
chk("обновление — сохранёнными заголовками, одним запросом, без перебора: тот же User-Agent и тот же HWID",
    r.get("ok") and len(agents()) == 1 and last_conf() == first, [agents(), last_conf(), first])
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "app", "auto")
chk("подобрать заново — HWID и метка те же: провайдер видит то же устройство",
    r.get("ok") and sconf().get("HWID_happ") == hw and len(agents()) == 2 and last_conf() == first, [r.get("log"), agents()])
rc, out, _ = sh("_api_readonly xray sub app auto || echo RW; _api_wants_stdin xray sub app custom && echo IN; "
                "_api_wants_stdin xray sub app happ || echo NOIN")
chk("xray sub app — запись (через очередь); stdin — только для своих заголовков", all(k in out for k in ("RW", "IN", "NOIN")), out)

print("── Приложение: выбрать заранее, свои заголовки ──")
r = api("xray", "sub", "off")
r = api("xray", "sub", "app", "happ")
chk("подписки нет — приложение запоминается до адреса", r.get("ok") and "когда задашь адрес" in r.get("log", "")
    and sconf().get("APP") == "happ" and api("xray", "sub")["data"].get("app") == "happ", [r.get("log"), sconf()])
HONLY = "https://honly.example.org/sub/HONLYTOKEN"
serve("HONLYTOKEN", None, rc=22, err="curl: (22) The requested URL returned error: 403")
serve("HONLYTOKEN.happ", b64(L_TROJAN), H)
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "set", stdin="happ://add/" + HONLY + "\n")
d = api("xray", "sub")["data"]
chk("ссылка happ://add/… — взят адрес; приложение Happ: v2rayN не пробуется, Happ — один запрос, с HWID",
    r.get("ok") and sconf().get("URL") == HONLY and [a.split("/")[0] for a in agents()] == ["Happ"]
    and d.get("got") == "happ" and d.get("hwid") is True and "X-HWID" in last_conf(), [r.get("log"), agents(), d])
CUST = "# мой провайдер\nUser-Agent: Happ/9.9.9/custom\nX-Token: abc 123\nX-Empty:\nAccept-Encoding: gzip\n"
r = api("xray", "sub", "app", "custom", stdin=CUST)
lc = last_conf()
chk("свои заголовки: User-Agent и X-Token ушли; комментарий, пустое значение и Accept-Encoding — пропущены",
    r.get("ok") and 'user-agent = "Happ/9.9.9/custom"' in lc and 'header = "X-Token: abc 123"' in lc
    and "X-Empty" not in lc and "Accept-Encoding" not in lc and sconf().get("APP") == "custom"
    and api("xray", "sub")["data"].get("got") == "custom", [r.get("log"), lc])
before = sconf()
for bad, want in (("Host: evil.example\n", "само соединение"), ('X-A: a"b\n', "без кавычек"),
                  ("просто строка\n", "Имя: значение"), ("X A: b\n", "латиница"), ("\n# пусто\n", "ни одного"),
                  ("X-A: a\\nurl = file:///etc/passwd\n", "без кавычек")):
    r = api("xray", "sub", "app", "custom", stdin=bad)
    chk(f"свои заголовки «{bad.strip()[:24]}» — отказ, подписка как была", not r.get("ok") and want in r.get("log", "")
        and sconf() == before, r.get("log"))
r = api("xray", "sub", "app", "custom", stdin="User-Agent: Nobody/1.0\n")
chk("с новыми заголовками серверы не пришли — приложение не сменилось, подписка как была",
    not r.get("ok") and "не сменилось" in r.get("log", "") and sconf().get("APP") == "custom"
    and base64.b64decode(sconf().get("CUSTOM", "")).decode().startswith("User-Agent: Happ/9.9.9"), [r.get("log"), sconf()])

print("── Приложение: старые установки, чужой sub.conf, сеть ──")
legacy = {k: v for k, v in sconf().items() if k not in ("APP", "APPGOT", "HEADERS", "CUSTOM", "HWID", "STAMP")}
serve("HONLYTOKEN", b64(L_TROJAN), H)
open(SUBCONF, "w").write("".join("%s=%s\n" % kv for kv in legacy.items()))
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "update")
d = api("xray", "sub")["data"]
chk("подписка из прошлой версии (без заголовков) — обновляется как раньше, v2rayN; в статусе — v2rayN",
    r.get("ok") and agents() == ["v2rayN/7.0"] and d.get("got") == "v2rayn" and d.get("app_label") == "Авто → v2rayN"
    and "APPGOT" not in sconf(), [agents(), d])
bad = base64.b64encode(b'X-A: x"\nurl = "file:///etc/passwd').decode()
open(SUBCONF, "a").write("HEADERS=%s\n" % bad)
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "update")
chk("sub.conf из чужого бэкапа с подсунутыми заголовками — отказ до curl, в конфиг curl ничего не попало",
    not r.get("ok") and "Заголовки запроса" in r.get("log", "") and not agents(), [r.get("log"), agents()])
open(SUBCONF, "w").write("".join("%s=%s\n" % kv for kv in legacy.items()))
serve("DOWNTOKEN", None, rc=6, err="curl: (6) Could not resolve host: down.example.org")
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "set", stdin="https://down.example.org/sub/DOWNTOKEN\n")
chk("сайт подписки недоступен — перебор не продолжается: один запрос, причина — сеть",
    not r.get("ok") and len(agents()) == 1 and "не найден" in r.get("log", ""), [r.get("log"), agents()])
for link, want in (("happ://crypt3/AAAABBBB", "зашифрованная ссылка Happ"),
                   ("happ://add/https://w.example.org/sub/T1#Имя", "U=https://w.example.org/sub/T1#Имя"),
                   ("sub://" + base64.urlsafe_b64encode(b"https://w.example.org/sub/T2").decode().rstrip("="),
                    "U=https://w.example.org/sub/T2"),
                   ("clash://install-config?url=https%3A%2F%2Fw.example.org%2Fsub%2FT3", "U=https://w.example.org/sub/T3"),
                   ("v2rayng://install-sub?nothing", "а не адрес подписки"),
                   ("https://w.example.org/sub/happ://x", "U=https://w.example.org/sub/happ://x")):
    rc, out, _ = sh(f'_xsub_url_norm "{link}" && echo "U=$XSUB_URL"')
    chk(f"ссылка «{link[:34]}» → {want[:40]}", want in out, out)

print("── Имена серверов: конфиг-балансировщик и свои конфиги ──")


def vl(host, extra=None):
    o = {"tag": "proxy", "protocol": "vless",
         "settings": {"vnext": [{"address": host, "port": 443, "users": [{"id": UUID, "encryption": "none"}]}]},
         "streamSettings": {"network": "tcp", "security": "reality",
                            "realitySettings": {"serverName": "www.example.com", "publicKey": "K", "fingerprint": "chrome"}}}
    o.update(extra or {})
    return o


BAL = [{"remarks": "Оптимальная локация", "outbounds": [
        dict(vl("de.example.net"), tag="proxy"), dict(vl("fi.example.net"), tag="proxy-2"),
        dict(vl("nl.example.net"), tag="proxy-3"), {"tag": "direct", "protocol": "freedom"}],
        "routing": {"balancers": [{"tag": "b", "selector": ["proxy"]}]}},
       {"remarks": "🇩🇪 Германия #1", "outbounds": [vl("de.example.net", {"mux": {"enabled": False}})]},
       {"remarks": "🇫🇮 Финляндия #1", "outbounds": [vl("fi.example.net")]}]
d, out = parse(json.dumps(BAL))
chk("сервер и в балансировщике, и своим конфигом (выход чуть иной) — один, с именем своего конфига; "
    "только в балансировщике — «remarks · адрес», а не «· proxy-3»",
    [i["name"] for i in d.get("items", [])] == ["🇩🇪 Германия #1", "🇫🇮 Финляндия #1", "Оптимальная локация · nl.example.net"],
    [out, [i.get("name") for i in d.get("items", [])]])
LONG = "vless://%s@0.0.0.0:1?type=tcp#%s" % (UUID, "Включите отправку HWID в настройках вашего приложения и обновите подписку")
d, out = parse(b64(LONG))
chk("длинный текст заглушки — до 60 знаков по границе слова, с «…»",
    "«Включите отправку HWID в настройках вашего приложения и…»" in out, out)

print("── Название подписки ──")
serve("PICKYTOKEN", b64(STUB))
serve("PICKYTOKEN.happ-hwid", b64(FIVE), H)
r = api("xray", "sub", "set", stdin=PICKY + "\n  Мой провайдер  \n")
d = api("xray", "sub")["data"]
chk("название — второй строкой stdin при задании; в статусе подписки и в xray status",
    r.get("ok") and d.get("name") == "Мой провайдер" and api("xray", "status")["data"].get("sub_name") == "Мой провайдер",
    [r.get("log"), d.get("name")])
r = api("xray", "sub", "name", "x" * 33)
chk("название длиннее 32 — отказ, прежнее на месте", not r.get("ok") and api("xray", "sub")["data"].get("name") == "Мой провайдер", r.get("log"))
r = api("xray", "sub", "name", "Работа|VPN")
chk("своё название меняется; «|» и управляющие символы — пробелом", r.get("ok") and api("xray", "sub")["data"].get("name") == "Работа VPN", r)
r = api("xray", "sub", "name")
chk("пустое название — как в подписке (profile-title)", r.get("ok") and api("xray", "sub")["data"].get("name") == "Мой VPN", r)

print("── HWID приложений ──")
hk = sconf().get("HWID_happ")
r = api("xray", "sub", "off")
chk("подписка убрана, а «устройство» осталось: HWID приложений и метка — в sub.conf, адреса нет",
    r.get("ok") and hk and sconf().get("HWID_happ") == hk and "URL" not in sconf() and "STAMP" in sconf()
    and api("xray", "sub")["data"]["set"] is False, sconf())
r = api("xray", "sub", "set", stdin=PICKY + "\n")
chk("подписка задана снова — тот же HWID и та же метка: провайдер видит то же устройство, а не новое",
    r.get("ok") and 'header = "X-HWID: %s"' % hk in last_conf(), [r.get("log"), last_conf()])
r = api("xray", "sub", "set", stdin=PICKY + "\n\nIGNORED-HWID\n")
chk("лишняя (третья) строка stdin — не HWID: свой HWID задать нельзя", r.get("ok") and "IGNORED-HWID" not in open(SUBCONF).read()
    and "IGNORED-HWID" not in last_conf(), sconf())
import re as _re
rc, out, _ = sh('_xsub_hdrs v2raytun; echo ---; _xsub_hdrs v2raytun-hwid')
a, _, a2 = out.partition("---")
vh = (_re.search(r"^X-HWID: (.*)$", a, _re.M) or [None, ""])[1]
chk("v2RayTun Android: как его видит провайдер — v2raytun/android, Android 17, модель телефона; HWID — свой, 16 HEX "
    "как Android ID, всегда тот же, не тот, что у Happ",
    a.split("\n")[0] == "User-Agent: v2raytun/android" and _re.fullmatch(r"[0-9A-F]{16}", vh) and vh.lower() != hk
    and "X-Device-OS: Android" in a and "X-Ver-OS: Android 17" in a and "X-Device-Model: " in a
    and a2.strip() == a.strip() and sconf().get("HWID_v2raytun") == vh, out)
rc, out, _ = sh('_xsub_hdrs incy; echo ---; _xsub_hdrs incy')
a, _, a2 = out.partition("---")
chk("INCY Android: как его видит провайдер — INCY/4.0.6/android Dalvik, «Android / 17»; HWID — свой UUID заглавными, "
    "всегда тот же",
    a.split("\n")[0] == "User-Agent: INCY/4.0.6/android Dalvik/2.1.0"
    and _re.search(r"^X-HWID: [0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$", a, _re.M)
    and "X-Device-OS: Android" in a and "X-Ver-OS: 17" in a and a2.strip() == a.strip(), out)
rc, out, _ = sh('_xsub_set HWID_happ= HWOWN= "HWID=00aa11bb22cc33dd"; _xsub_hdrs happ | grep HWID; '
                '_xsub_set HWID_happ= HWOWN=1; _xsub_hdrs happ | grep HWID')
chk("сборки до разделения: общий HWID — у Happ (провайдер его так и знает); заданный тогда «свой» — не берётся",
    out.split("\n")[0] == "X-HWID: 00aa11bb22cc33dd" and "00aa11bb22cc33dd" not in out.split("\n")[1], out)
rc, out, _ = sh('_xsub_set APPGOT=happ-hwid; _xsub_got; _xsub_label happ-hwid')
chk("подписка из тестовой сборки (вариант …-hwid) — то же приложение", out.split("\n")[:2] == ["happ", "Happ iOS"], out)
rc, out, _ = sh("_xsub_tries auto; _xsub_tries v2raytun; _xsub_tries happ")
chk("авто: сперва v2rayN без HWID, потом приложения с HWID; выбранное приложение — один вариант",
    out.split("\n")[:3] == ["v2rayn happ incy v2raytun", "v2raytun", "happ"], out)
print("── Проверка выходов ──")
# curl для Python-помощника — файл в PATH (функция curl из EXTRA — только для оболочки):
# порт входа → ответ; FAKE_DEAD — порты, где выход не отвечает; задержка — по номеру
CHK = os.path.join(TMP, "chkbin")
os.makedirs(CHK, exist_ok=True)
with open(os.path.join(CHK, "curl"), "w") as f:
    f.write("""#!/usr/bin/env bash
p=""; u="${!#}"; while (( $# )); do [[ "$1" == --socks5-hostname ]] && { p="${2##*:}"; shift; }; shift; done
[[ "$u" == *gstatic* && " $FAKE_GSTATIC " == *" $p "* ]] && { printf '000 0.000'; exit 7; }
echo "$p" >> "$SUBSRV/chk-calls"
[[ " $FAKE_DEAD " == *" $p "* ]] && { printf '000 0.000'; exit 7; }
printf '204 0.%03d' $(( 100 + (p - 45000) * 10 ))
""")
os.chmod(os.path.join(CHK, "curl"), 0o755)


def capi(*a, dead="", gstatic=""):
    return api(*a, env={"PATH": CHK + ":" + ENV["PATH"], "XRAY_CHECK_BASE": "45000", "FAKE_DEAD": dead, "FAKE_GSTATIC": gstatic})


CHECKF = os.path.join(XDIR, "check.tsv")
xt = tags()
open(CHECKF, "w").write("sub_gone_example_net_443\t50\t0\t1700000000\n")
r = capi("xray", "check", dead="45001")
rows = [ln.split("\t") for ln in open(CHECKF).read().splitlines()] if os.path.exists(CHECKF) else []
names = dict(ln.split("\t", 1) for ln in open(SUBLIST).read().splitlines() if "\t" in ln)
chk("xray check: каждый выход своим входом во временном Xray, запрос через каждый; итог — отвечают, быстрее всех, "
    "не отвечают — по именам",
    r.get("ok") and len(rows) == len(xt) and [x[0] for x in rows] == xt and rows[1][1] == "0" and rows[0][1] == "100"
    and ("Отвечают %d из %d" % (len(xt) - 1, len(xt))) in r.get("log", "")
    and names.get(xt[0], xt[0]) + " (100 мс)" in r.get("log", "") and "Не отвечают: " + names.get(xt[1], xt[1]) in r.get("log", ""),
    [r.get("log"), rows, xt])
chk("TCP до сервера: адрес не находится — 0, проверка не падает; итога ушедшего выхода нет",
    all(x[2] == "0" for x in rows) and not any(x[0] == "sub_gone_example_net_443" for x in rows), rows)
outs = {o["tag"]: o for o in api("xray", "status")["data"]["outs"]}
chk("xray status: у выходов мс, TCP и время проверки", outs[xt[0]]["ms"] == 100 and outs[xt[1]]["ms"] == 0
    and outs[xt[0]]["at"] > 0, outs)
log = api("xray", "status").get("log", "")
chk("текстовый статус: «Проверка: отвечают N из M · быстрее всех …» (пустое имя у своего выхода не сбивает)",
    ("отвечают %d из %d" % (len(xt) - 1, len(xt))) in log and "быстрее всех %s (100 мс)" % names.get(xt[0], xt[0]) in log, log)
at0 = {x[0]: x[3] for x in rows}
time.sleep(1.1)
r = capi("xray", "check", xt[1])
rows2 = {x.split("\t")[0]: x.split("\t") for x in open(CHECKF).read().splitlines()}
chk("проверить один выход: его итог новый, остальные — как были", r.get("ok") and rows2[xt[1]][1] != "0"
    and rows2[xt[1]][3] != at0[xt[1]] and rows2[xt[0]][3] == at0[xt[0]] and len(rows2) == len(xt), [r.get("log"), rows2])
calls_before = open(os.path.join(SUBSRV, "chk-calls")).read().count("\n")
r = capi("xray", "check", "auto")
chk("check auto (таймер): проверка была меньше 50 минут назад — не повторяется", r.get("ok")
    and open(os.path.join(SUBSRV, "chk-calls")).read().count("\n") == calls_before, r)
os.utime(CHECKF, (time.time() - 3600,) * 2)
r = capi("xray", "check", "auto")
chk("check auto: час прошёл — проверяет, молча, итог — в журнал", r.get("ok")
    and open(os.path.join(SUBSRV, "chk-calls")).read().count("\n") > calls_before and "Отвечают" not in r.get("log", ""), r)
XC = os.path.join(XDIR, "config.json")
os.utime(CHECKF, (os.path.getmtime(XC) - 5,) * 2)
n0 = open(os.path.join(SUBSRV, "chk-calls")).read().count("\n")
capi("xray", "check", "auto")
chk("check auto: серверы менялись после проверки — проверяет сразу, прежний итог не выдаётся за новый",
    open(os.path.join(SUBSRV, "chk-calls")).read().count("\n") > n0)
r = capi("xray", "check", gstatic="45000 45001")
chk("проверка: у выхода закрыт gstatic или запрос потерялся — второй адрес, а не «не отвечает»",
    "Не отвечают" not in r.get("log", "") and "Отвечают %d из %d" % (len(xt), len(xt)) in r.get("log", ""), r.get("log"))
conf0 = open(XC).read()
said = {}
for strat in ("random", "roundRobin", "leastPing"):
    sh('py xray-balancer "$XRAY_CONF" %s' % strat)
    said[strat] = "Переключи его на leastPing" in capi("xray", "check", dead="45001").get("log", "")
said["живые"] = "Переключи его" in capi("xray", "check").get("log", "")
chk("проверка: random и roundRobin при неотвечающих выходах — совет перейти на leastPing; при leastPing — нет",
    said == {"random": True, "roundRobin": True, "leastPing": False, "живые": False}, said)
hy = {"outbounds": [{"tag": "hy", "protocol": "hysteria", "settings": {"address": "h.example.net", "port": 443}},
                    {"tag": "tc", "protocol": "trojan", "settings": {"servers": [{"address": "t.example.net", "port": 443}]}}]}
json.dump(hy, open(os.path.join(TMP, "hy.json"), "w"))
rc, out, _ = sh('py xray-check-conf "%s/hy.json" "%s/hy.out" 45000' % (TMP, TMP))
chk("проверка: у сервера на UDP (hysteria2) TCP-пинга нет — и не ждём его", [x.split("\t")[3] for x in out.strip().splitlines()] == ["0", "443"], out)
open(XC, "w").write(conf0)
svc = open(os.path.join(UNITS, "awg-xray-sub.service")).read()
chk("таймер подписки: после обновления — проверка выходов (сбой проверки не роняет службу)",
    "ExecStartPost=-" in svc and "api xray check auto" in svc, svc)
open(os.path.join(UNITS, "awg-xray-sub.service"), "w").write(svc.replace("ExecStartPost=-" , "#"))
reset_calls()
sh("xray_sub_watchdog")
chk("служба из прежней версии (без проверки) — сторож переписывает", "api xray check auto"
    in open(os.path.join(UNITS, "awg-xray-sub.service")).read(), calls())
rc, out, _ = sh("_api_readonly xray check || echo RW")
chk("xray check — через очередь (пишет итог)", "RW" in out, out)

print("── Исключить серверы ──")
tg = tags()
open(PEERS, "w").write("10.23.45.7|sub_de1_example_net_8443\n")
r = api("xray", "sub", "skip", stdin="trojan, нет-такого\nsub_de1_example_net_8443\n")
d = api("xray", "sub")["data"]
srv = {x["tag"]: x for x in d.get("servers", [])}
chk("исключить: руками (тег) и фильтром по имени (часть имени, без регистра) — не выходы; одним запросом, сохранёнными "
    "заголовками; клиент исключённого — на выход по умолчанию",
    r.get("ok") and "sub_de1_example_net_8443" not in tags() and "sub_fi1_example_net_443" not in tags()
    and "sub_nl1_example_net_443" in tags() and d.get("excluded") == 2 and d.get("filter") == "trojan, нет-такого"
    and "исключено 2" in r.get("log", "") and open(PEERS).read() == "10.23.45.7\n", [r.get("log"), tags(), d])
chk("список всех серверов — с пометкой, кто исключён руками, кто фильтром (выбор в боте и панели)",
    srv.get("sub_de1_example_net_8443", {}).get("skip") is True and srv.get("sub_fi1_example_net_443", {}).get("filt") is True
    and srv.get("sub_nl1_example_net_443", {}).get("skip") is False and srv["sub_nl1_example_net_443"]["name"] == "🇳🇱 Нидерланды",
    d.get("servers"))
r = api("xray", "sub", "update")
chk("обновление — исключённые не возвращаются", r.get("ok") and "sub_de1_example_net_8443" not in tags()
    and "sub_fi1_example_net_443" not in tags(), tags())
before = sconf()
all_before = open(os.path.join(XDIR, "sub.all")).read()
r = api("xray", "sub", "skip", stdin="нидерланды, vmess, trojan, ss, hy2\n")
chk("исключить все — отказ, исключения как были", not r.get("ok") and "все серверы подписки исключены" in r.get("log", "")
    and sconf().get("SKIP") == before.get("SKIP") and sconf().get("FILTER") == before.get("FILTER"), r.get("log"))
chk("исключить все — список с галочками тоже как был", open(os.path.join(XDIR, "sub.all")).read() == all_before)
r = api("xray", "sub", "skip", stdin="\nsub_x;rm -rf /\n")
chk("тег не сервера подписки — отказ", not r.get("ok") and "Не тег сервера" in r.get("log", ""), r.get("log"))
r = api("xray", "sub", "skip", stdin="\n")
chk("пусто — исключений нет, серверы вернулись", r.get("ok") and set(tg) <= set(tags()) and api("xray", "sub")["data"].get("excluded") == 0,
    [r.get("log"), tags()])
rc, out, _ = sh("xray_sub_skip_menu", stdin="1 9\nf\nvmess\n\n")
d = api("xray", "sub")["data"]
first = (open(os.path.join(XDIR, "sub.all")).read().splitlines() or [""])[0].split("\t")[0]
chk("меню awg2: номер — снять, f — фильтр, Enter — применить (номер вне списка — пропуск)",
    "[~] DE vmess" in out and d.get("filter") == "vmess" and first and first not in tags() and d.get("excluded") == 2, [out[-600:], d])
api("xray", "sub", "skip", stdin="\n")
rc, out, _ = sh("_api_wants_stdin xray sub skip && echo IN; _api_readonly xray sub skip || echo RW")
chk("skip — stdin и запись через очередь", "IN" in out and "RW" in out, out)

print("── Время обновления ──")
r = api("xray", "sub", "every", "3")
d = api("xray", "sub")["data"]
chk("своё время обновления: раз в 3 ч — вместо интервала из подписки", r.get("ok") and d.get("every") == 3 and d.get("every_set") == "3", d)
r = api("xray", "sub", "every", "0")
rc, out, _ = sh('_xsub_set "CHECKED=1" "UPDATED=1"; _xsub_due && echo DUE || echo NODUE')
d = api("xray", "sub")["data"]
chk("только вручную: таймер не обновляет, срок не наступает никогда", r.get("ok") and "NODUE" in out and d.get("every") == 0
    and d.get("next") == 0 and "только вручную" in r.get("log", ""), [r.get("log"), out, d])
r = api("xray", "sub", "every", "25")
chk("больше суток — отказ", not r.get("ok") and api("xray", "sub")["data"].get("every_set") == "0", r.get("log"))
r = api("xray", "sub", "every", "auto")
d = api("xray", "sub")["data"]
chk("авто — снова как велит подписка", r.get("ok") and d.get("every_set") == "" and d.get("every") == 12, d)

print("── Несколько подписок ──")
L = api("xray", "sub", "list")["data"]
chk("xray sub list: заданные подписки и номер для новой", [x["id"] for x in L.get("subs", [])] == [1] and L.get("next") == 2, L)
TWO = "\n".join(["trojan://p@two.example.net:443?security=tls&sni=two.example.net#Two A",
                 "trojan://p@three.example.net:443?security=tls&sni=three.example.net#Three"])
serve("SECONDTOKEN", b64(TWO), "HTTP/1.1 200 OK\r\nprofile-title: Второй\r\n\r\n")
t1 = [t for t in tags() if t.startswith("sub_")]
r = api("xray", "sub", "2", "set", stdin="https://two.example.org/sub/SECONDTOKEN\nРабочая\n")
d2 = api("xray", "sub", "2")["data"]
chk("вторая подписка (xray sub 2 set): свои теги sub2_…, свои файлы; серверы первой не тронуты",
    r.get("ok") and "sub2_two_example_net_443" in tags() and "sub2_three_example_net_443" in tags()
    and [t for t in tags() if t.startswith("sub_")] == t1 and os.path.exists(os.path.join(XDIR, "sub2.conf"))
    and d2.get("id") == 2 and d2.get("name") == "Рабочая" and d2.get("count") == 2, [r.get("log"), tags(), d2])
st = api("xray", "status")["data"]
outs = {o["tag"]: o for o in st.get("outs", [])}
chk("xray status: подписки списком (номер, начало тегов, название), имена серверов — из обеих",
    [(x["id"], x["pfx"]) for x in st.get("subs", [])] == [(1, "sub_"), (2, "sub2_")] and st["subs"][1]["name"] == "Рабочая"
    and outs["sub2_two_example_net_443"]["name"] == "Two A" and outs[t1[0]]["name"], st.get("subs"))
L = api("xray", "sub", "list")["data"]
chk("list: обе, номер для новой — 3", [x["id"] for x in L.get("subs", [])] == [1, 2] and L.get("next") == 3
    and L["subs"][1]["count"] == 2, L)
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "update")
chk("обновление первой — серверы второй на месте", r.get("ok") and "sub2_two_example_net_443" in tags() and len(agents()) == 1, r.get("log"))
r = api("xray", "sub", "2", "skip", stdin="\n" + t1[0] + "\n")
chk("исключить у второй сервер первой — отказ", not r.get("ok") and "этой подписки" in r.get("log", ""), r.get("log"))
sh('for id in 1 2; do _xsub_use "$id"; _xsub_set "CHECKED=$(( $(date +%s) - 4000 ))" "UPDATED=$(( $(date +%s) - 25 * 3600 ))"; done')
open(os.path.join(SUBSRV, "agents"), "w").close()
r = api("xray", "sub", "update", "auto")
chk("таймер (update auto без номера) — обновляет все подписки, у которых подошёл срок", r.get("ok") and len(agents()) == 2,
    [r.get("log"), agents()])
rc, out, _ = sh("_api_readonly xray sub 2 && echo R1; _api_readonly xray sub 2 status && echo R2; _api_readonly xray sub list && echo R3; "
                "_api_readonly xray sub 2 set || echo W1; _api_readonly xray sub 2 status x || echo W2; "
                "_api_wants_stdin xray sub 2 set && echo I1; _api_wants_stdin xray sub 2 skip && echo I2; "
                "_api_wants_stdin xray sub 2 app custom && echo I3; _api_wants_stdin xray sub 2 update || echo I4")
chk("номер подписки: статус и список — чтение, set/skip/app custom — stdin, лишнее слово — запись",
    all(k in out for k in ("R1", "R2", "R3", "W1", "W2", "I1", "I2", "I3", "I4")), out)
r = api("xray", "sub", "2", "off")
chk("убрать вторую: её серверы и файлы ушли, первая и таймер остались", r.get("ok") and not any(t.startswith("sub2_") for t in tags())
    and [t for t in tags() if t.startswith("sub_")] == t1 and not os.path.exists(os.path.join(XDIR, "sub2.list"))
    and os.path.exists(os.path.join(UNITS, "awg-xray-sub.timer")) and api("xray", "sub", "list")["data"]["next"] == 2,
    [r.get("log"), tags()])

rc, out, _ = sh("_api_wants_stdin xray sub hwid set || echo NOIN; _api_readonly xray sub name x || echo RW2; "
                "type xray_sub_hwid 2>/dev/null || echo NOHW")
chk("своего HWID нет: ни команды, ни stdin для неё; name — запись через очередь", all(k in out for k in ("NOIN", "RW2", "NOHW")), out)

# ══ часть: общее
summary()
