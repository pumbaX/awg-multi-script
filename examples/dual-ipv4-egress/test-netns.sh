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
c="awg-egress-client-$$"
s="awg-egress-server-$$"
u="awg-egress-upstream-$$"
cleanup() {
  local n
  for n in "$c" "$s" "$u"; do
    ip netns pids "$n" 2>/dev/null | xargs -r kill 2>/dev/null || true
    ip netns del "$n" 2>/dev/null || true
  done
}
trap cleanup EXIT

for n in "$c" "$s" "$u"; do ip netns add "$n"; ip -n "$n" link set lo up; done
ip link add "ec$$" type veth peer name "es$$"
ip link set "ec$$" netns "$c"
ip link set "es$$" netns "$s"
ip -n "$c" link set "ec$$" name vpn0
ip -n "$s" link set "es$$" name awg0
ip link add "ew$$" type veth peer name "eu$$"
ip link set "ew$$" netns "$s"
ip link set "eu$$" netns "$u"
ip -n "$s" link set "ew$$" name eth0
ip -n "$u" link set "eu$$" name eth0
ip -n "$c" addr add 10.23.45.2/24 dev vpn0
ip -n "$s" addr add 10.23.45.1/24 dev awg0
ip -n "$s" addr add 203.0.113.10/24 dev eth0
ip -n "$s" addr add 198.51.100.10/24 dev eth0
ip -n "$u" addr add 203.0.113.1/24 dev eth0
ip -n "$u" addr add 198.51.100.1/24 dev eth0
ip -n "$u" addr add 192.0.2.10/32 dev lo
ip -n "$c" link set vpn0 up
ip -n "$s" link set awg0 up
ip -n "$s" link set eth0 up
ip -n "$u" link set eth0 up
ip -n "$c" route add default via 10.23.45.1
ip -n "$s" route add default via 203.0.113.1
ip netns exec "$s" sysctl -qw net.ipv4.ip_forward=1
ip netns exec "$s" iptables -t nat -A POSTROUTING -s 10.23.45.0/24 -o eth0 -j MASQUERADE

ip netns exec "$u" python3 -c '
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.client_address[0].encode())
    def log_message(self, *args):
        pass
ThreadingHTTPServer(("192.0.2.10", 8080), Handler).serve_forever()
' >/dev/null 2>&1 &

url=http://192.0.2.10:8080/
baseline=$(ip netns exec "$c" curl --retry 4 --retry-connrefused --retry-delay 0 -fsS -m 3 "$url")
test "$baseline" = 203.0.113.10
echo "PASS: baseline client uses primary IPv4"
ip -n "$s" route add 198.51.100.0/24 dev eth0 table 178
ip -n "$s" route add throw 10.23.45.0/24 table 178
ip -n "$s" route add default via 198.51.100.1 dev eth0 table 178
ip -n "$s" rule add from 198.51.100.10/32 table 178 priority 298
ip -n "$s" rule add from 10.23.45.0/24 table 178 priority 299
ip -n "$s" rule add fwmark 0x52420000/0xffff0000 prohibit priority 85
ip netns exec "$s" nft -c -f "$RULES"
ip netns exec "$s" nft -f "$RULES"

client=$(ip netns exec "$c" curl -fsS -m 3 "$url")
test "$client" = 198.51.100.10
# Require the example's SNAT rule to actually match: an empty file must fail,
# even if MASQUERADE happens to choose the secondary address on this kernel.
ip netns exec "$s" nft -j list chain inet toolza_awg_egress postrouting |
  python3 -c 'import json,sys
d=json.load(sys.stdin)
n=sum(e.get("counter",{}).get("packets",0)
      for x in d["nftables"] for e in x.get("rule",{}).get("expr",[]))
assert n > 0, "SNAT rule did not match a new client connection"
print("PASS: client uses secondary IPv4 and SNAT counter advanced")'

host=$(ip netns exec "$s" curl -fsS -m 3 "$url")
bound=$(ip netns exec "$s" curl --interface 198.51.100.10 -fsS -m 3 "$url")
test "$host" = 203.0.113.10
test "$bound" = 198.51.100.10
echo "PASS: ordinary host output stays primary; explicit source binding works"
ip -n "$s" route get 10.23.45.2 from 10.23.45.1 | grep -q 'dev awg0'
if ip -n "$s" route get 192.0.2.20 from 10.23.45.2 iif awg0 mark 0x52420000; then
  echo "FAIL: prohibit rule was bypassed" >&2
  exit 1
fi
echo "PASS: internal return route and higher-priority prohibit are preserved"
ip netns exec "$s" nft -f "$RULES"
test "$(ip netns exec "$c" curl -fsS -m 3 "$url")" = 198.51.100.10
ip netns exec "$s" nft -j list chain inet toolza_awg_egress postrouting |
  python3 -c 'import json,sys
d=json.load(sys.stdin)
assert sum("rule" in x for x in d["nftables"]) == 1, "duplicate SNAT rules"'
echo "PASS: repeated load keeps egress and does not duplicate rules"
