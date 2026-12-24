#!/usr/bin/env bash
# Root-only, isolated Linux test. No public traffic or production route changes.
set -euo pipefail

if (( EUID != 0 )); then
  echo "SKIP: root is required for network namespaces" >&2
  exit 77
fi
for cmd in ip iptables nft curl python3; do
  command -v "$cmd" >/dev/null || { echo "SKIP: missing $cmd" >&2; exit 77; }
done

HERE=$(cd "$(dirname "$0")" && pwd)
RULES="${1:-$HERE/awg-egress.nft}"
test -r "$RULES"
suffix="$$"
c="awg-egress-client-$suffix"
c2="awg-egress-wgobf-client-$suffix"
k="awg-egress-container-$suffix"
s="awg-egress-server-$suffix"
u="awg-egress-upstream-$suffix"
cleanup() {
  local n
  for n in "$c" "$c2" "$k" "$s" "$u"; do
    ip netns pids "$n" 2>/dev/null | xargs -r kill 2>/dev/null || true
    ip netns del "$n" 2>/dev/null || true
  done
}
trap cleanup EXIT

for n in "$c" "$c2" "$k" "$s" "$u"; do ip netns add "$n"; ip -n "$n" link set lo up; done

# AWG client (awg0)
ip link add "ec$suffix" type veth peer name "es$suffix"
ip link set "ec$suffix" netns "$c"; ip link set "es$suffix" netns "$s"
ip -n "$c" link set "ec$suffix" name vpn0
ip -n "$s" link set "es$suffix" name awg0
# WG + obfuscator client (wgobf0)
ip link add "wc$suffix" type veth peer name "ws$suffix"
ip link set "wc$suffix" netns "$c2"; ip link set "ws$suffix" netns "$s"
ip -n "$c2" link set "wc$suffix" name vpn2
ip -n "$s" link set "ws$suffix" name wgobf0
# Local container network behind docker0-like interface
ip link add "kc$suffix" type veth peer name "ks$suffix"
ip link set "kc$suffix" netns "$k"; ip link set "ks$suffix" netns "$s"
ip -n "$k" link set "kc$suffix" name eth0
ip -n "$s" link set "ks$suffix" name docker0
# Physical uplink and upstream router
ip link add "ew$suffix" type veth peer name "eu$suffix"
ip link set "ew$suffix" netns "$s"; ip link set "eu$suffix" netns "$u"
ip -n "$s" link set "ew$suffix" name eth0
ip -n "$u" link set "eu$suffix" name eth0

ip -n "$c" addr add 10.23.45.2/24 dev vpn0
ip -n "$s" addr add 10.23.45.1/24 dev awg0
ip -n "$c2" addr add 10.24.46.2/24 dev vpn2
ip -n "$s" addr add 10.24.46.1/24 dev wgobf0
ip -n "$k" addr add 172.17.0.2/16 dev eth0
ip -n "$s" addr add 172.17.0.1/16 dev docker0
ip -n "$s" addr add 203.0.113.10/24 dev eth0
ip -n "$s" addr add 198.51.100.10/24 dev eth0
ip -n "$u" addr add 203.0.113.1/24 dev eth0
ip -n "$u" addr add 198.51.100.1/24 dev eth0
ip -n "$u" addr add 192.0.2.10/32 dev lo
ip -n "$u" addr add 192.0.2.20/32 dev lo

for n in "$c" "$c2" "$k" "$s" "$u"; do
  for dev in vpn0 vpn2 eth0 awg0 wgobf0 docker0; do
    ip -n "$n" link set "$dev" up 2>/dev/null || true
  done
done
ip -n "$c" route add default via 10.23.45.1
ip -n "$c2" route add default via 10.24.46.1
ip -n "$k" route add default via 172.17.0.1
ip -n "$s" route add default via 203.0.113.1
ip netns exec "$s" sysctl -qw net.ipv4.ip_forward=1
# Baseline Toolza-like MASQUERADE (before any secondary-IP changes).
ip netns exec "$s" iptables -t nat -A POSTROUTING -s 10.23.45.0/24 -o eth0 -j MASQUERADE
ip netns exec "$s" iptables -t nat -A POSTROUTING -s 10.24.46.0/24 ! -o wgobf0 -j MASQUERADE

ip netns exec "$u" python3 -c '
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.client_address[0].encode())
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
' >/dev/null 2>&1 &
ip netns exec "$k" python3 -c '
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.client_address[0].encode())
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
' >/dev/null 2>&1 &

url_internet=http://192.0.2.10:8080/
url_ru=http://192.0.2.20:8080/
url_local=http://172.17.0.2:8081/
retry=(--retry 4 --retry-connrefused --retry-delay 0 -fsS -m 3)

baseline=$(ip netns exec "$c" curl "${retry[@]}" "$url_internet" 2>/dev/null)
test "$baseline" = 203.0.113.10
baseline2=$(ip netns exec "$c2" curl "${retry[@]}" "$url_internet" 2>/dev/null)
test "$baseline2" = 203.0.113.10
echo "PASS: baseline AWG and WGOBF clients use primary IPv4"

# Toolza v1.3.6-like rules: RU block (85), RU direct mark (90).
ip -n "$s" rule add fwmark 0x52420000/0xffff0000 prohibit priority 85
ip -n "$s" rule add fwmark 0x52550000/0xffff0000 lookup main priority 90
for dev in awg0 wgobf0; do
  ip netns exec "$s" iptables -t mangle -A PREROUTING -i "$dev" -d 192.0.2.20/32 \
    -j MARK --set-xmark 0x52550000/0xffff0000
done

# Table 178 + Netplan-like rules 298/299/300.
ip -n "$s" route add 198.51.100.0/24 dev eth0 table 178
ip -n "$s" route add throw 10.23.45.0/24 table 178
ip -n "$s" route add throw 10.24.46.0/24 table 178
ip -n "$s" route add default via 198.51.100.1 dev eth0 table 178
ip -n "$s" rule add from 198.51.100.10/32 table 178 priority 298
ip -n "$s" rule add from 10.23.45.0/24 table 178 priority 299
ip -n "$s" rule add from 10.24.46.0/24 table 178 priority 300

# Without rule 89, marked RU-direct traffic goes to main (gateway A), while
# SNAT will substitute source B -> broken path on a different gateway.
ip -n "$s" route get 192.0.2.20 from 10.23.45.2 iif awg0 mark 0x52550000 | grep -q 'via 203.0.113.1'
ip -n "$s" route get 192.0.2.20 from 10.24.46.2 iif wgobf0 mark 0x52550000 | grep -q 'via 203.0.113.1'
echo "PASS: without rule 89 RU-direct mark goes to main/A (reproducer)"

# Without rule 297, a container destination falls into table 178 default via B.
ip -n "$s" route get 172.17.0.2 from 10.23.45.2 iif awg0 | grep -q 'via 198.51.100.1'
echo "PASS: without rule 297 container route goes to table 178/B (reproducer)"

# Rules installed by awg-egress-policy.service.
ip -n "$s" rule add from 10.23.45.0/24 fwmark 0x52550000/0xffff0000 lookup 178 priority 89
ip -n "$s" rule add from 10.24.46.0/24 fwmark 0x52550000/0xffff0000 lookup 178 priority 89
ip -n "$s" rule add from 10.23.45.0/24 lookup main suppress_prefixlength 0 priority 297
ip -n "$s" rule add from 10.24.46.0/24 lookup main suppress_prefixlength 0 priority 297

ip -n "$s" route get 192.0.2.20 from 10.23.45.2 iif awg0 mark 0x52550000 | grep -q 'via 198.51.100.1'
ip -n "$s" route get 192.0.2.20 from 10.24.46.2 iif wgobf0 mark 0x52550000 | grep -q 'via 198.51.100.1'
echo "PASS: rule 89 sends RU-direct marked traffic to table 178/B"
ip -n "$s" route get 172.17.0.2 from 10.23.45.2 iif awg0 | grep -q 'dev docker0'
ip -n "$s" route get 172.17.0.2 from 10.24.46.2 iif wgobf0 | grep -q 'dev docker0'
echo "PASS: rule 297 keeps container network reachable via main"

ip netns exec "$s" nft -c -f "$RULES"
ip netns exec "$s" nft -f "$RULES"

for ns in "$c" "$c2"; do
  src=$(ip netns exec "$ns" curl -fsS -m 3 "$url_internet")
  test "$src" = 198.51.100.10
  ru=$(ip netns exec "$ns" curl -fsS -m 3 "$url_ru")
  test "$ru" = 198.51.100.10
done
echo "PASS: AWG and WGOBF clients use secondary IPv4 (internet and RU-direct)"

local_src=$(ip netns exec "$c" curl -fsS -m 3 "$url_local")
test "$local_src" = 10.23.45.2
local_src2=$(ip netns exec "$c2" curl -fsS -m 3 "$url_local")
# wgobf MASQUERADE (! -o wgobf0) may replace its source on docker0; reachability is what matters here.
test -n "$local_src2"
echo "PASS: clients keep access to server container network"

ip netns exec "$s" nft -j list chain inet toolza_awg_egress postrouting |
  python3 -c 'import json,sys
d=json.load(sys.stdin)
n=sum(e.get("counter",{}).get("packets",0)
      for x in d["nftables"] for e in x.get("rule",{}).get("expr",[]))
assert n > 0, "SNAT rule did not match a new client connection"
print("PASS: SNAT counter advanced for secondary IPv4")'

host=$(ip netns exec "$s" curl "${retry[@]}" "$url_internet")
bound=$(ip netns exec "$s" curl --interface 198.51.100.10 "${retry[@]}" "$url_internet")
test "$host" = 203.0.113.10
test "$bound" = 198.51.100.10
echo "PASS: ordinary host output stays primary; explicit source binding works"
ip -n "$s" route get 10.23.45.2 from 10.23.45.1 | grep -q 'dev awg0'
ip -n "$s" route get 10.24.46.2 from 10.24.46.1 | grep -q 'dev wgobf0'
if ip -n "$s" route get 192.0.2.20 from 10.23.45.2 iif awg0 mark 0x52420000 2>/dev/null; then
  echo "FAIL: prohibit rule was bypassed" >&2
  exit 1
fi
echo "PASS: internal return routes and higher-priority prohibit are preserved"
ip netns exec "$s" nft -f "$RULES"
test "$(ip netns exec "$c" curl -fsS -m 3 "$url_internet")" = 198.51.100.10
test "$(ip netns exec "$c2" curl -fsS -m 3 "$url_internet")" = 198.51.100.10
ip netns exec "$s" nft -j list chain inet toolza_awg_egress postrouting |
  python3 -c 'import json,sys
d=json.load(sys.stdin)
assert sum("rule" in x for x in d["nftables"]) == 1, "duplicate SNAT rules"'
echo "PASS: repeated load keeps egress and does not duplicate rules"
