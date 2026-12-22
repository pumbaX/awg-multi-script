# Система: проверка ОС, пакеты, systemd, sysctl, iptables, UFW.

# ── ОС ────────────────────────────────────────────────────
# Поддерживаются Ubuntu 24.04+ и Debian 12+. На них проверена сборка модуля
# через DKMS, наличие нужных заголовков ядра и поведение iptables (nft).
OS_ID="" OS_VER="" OS_CODENAME="" OS_LABEL=""

os_detect() {
  [[ -n "$OS_ID" ]] && return 0
  [[ -r /etc/os-release ]] || return 1
  # В os-release свой VERSION — читаем его только в подоболочке
  # shellcheck source=/dev/null
  IFS='|' read -r OS_ID OS_VER OS_CODENAME < <(. /etc/os-release \
    && printf '%s|%s|%s\n' "${ID:-}" "${VERSION_ID:-}" "${VERSION_CODENAME:-}")
  OS_LABEL="${OS_ID^} ${OS_VER:-${OS_CODENAME:-?}}"
  [[ -n "$OS_CODENAME" && -n "$OS_VER" ]] && OS_LABEL+=" ($OS_CODENAME)"
  return 0
}

# 0 — поддерживается; 1 — нет (причина в stdout).
os_supported() {
  os_detect || { echo "не удалось прочитать /etc/os-release"; return 1; }
  local major="${OS_VER%%.*}"
  case "$OS_ID" in
    ubuntu)
      [[ "$major" =~ ^[0-9]+$ ]] && (( major >= 24 )) && return 0
      echo "$OS_LABEL — нужна Ubuntu 24.04 или новее"
      ;;
    debian)
      # testing/sid живут без VERSION_ID — это заведомо новее 12
      [[ -z "$OS_VER" ]] && return 0
      [[ "$major" =~ ^[0-9]+$ ]] && (( major >= 12 )) && return 0
      echo "$OS_LABEL — нужен Debian 12 или новее"
      ;;
    *) echo "$OS_LABEL — поддерживаются только Ubuntu 24.04+ и Debian 12+" ;;
  esac
  return 1
}

# ── Пакеты ────────────────────────────────────────────────
APT_LAST_OUTPUT=""

# apt-get install с одной повторной попыткой после обновления индексов:
# на давно не обновлявшемся сервере первый отказ — 404 на .deb из старого индекса.
apt_install() {
  local rc=0
  export DEBIAN_FRONTEND=noninteractive
  APT_LAST_OUTPUT=$(apt-get install -y -q "$@" 2>&1) || rc=$?
  (( rc == 0 )) && return 0
  apt-get update -q >/dev/null 2>&1 || true
  rc=0
  APT_LAST_OUTPUT=$(apt-get install -y -q "$@" 2>&1) || rc=$?
  return "$rc"
}

apt_errors() { printf '%s\n' "$APT_LAST_OUTPUT" | grep -E '^E:' | head -3 | sed 's/^/      /' || true; }

# need_cmds "команда:пакет" ... — ставит пакеты для отсутствующих команд.
need_cmds() {
  local pair missing=()
  for pair in "$@"; do
    command -v "${pair%%:*}" &>/dev/null || missing+=("${pair#*:}")
  done
  (( ${#missing[@]} == 0 )) && return 0
  mapfile -t missing < <(printf '%s\n' "${missing[@]}" | sort -u)
  info "Ставлю пакеты: ${missing[*]}"
  if ! apt_install "${missing[@]}"; then
    err "Не удалось установить: ${missing[*]}"
    apt_errors
    return 1
  fi
}

# Пакеты заголовков для ядра $1 в порядке предпочтения. Точный пакет под
# работающее ядро есть почти всегда; мета-пакеты — на случай облачных ядер,
# у которых точный пакет уже убран из зеркала.
headers_candidates() {
  local k="$1" arch flavor
  echo "linux-headers-$k"
  arch=$(dpkg --print-architecture 2>/dev/null || echo amd64)
  os_detect
  if [[ "$OS_ID" == debian ]]; then
    [[ "$k" == *-cloud-* ]] && echo "linux-headers-cloud-$arch"
    echo "linux-headers-$arch"
  else
    flavor="${k##*-}"
    [[ "$flavor" =~ ^[a-z]+$ ]] && echo "linux-headers-$flavor"
    echo "linux-headers-generic"
  fi
}

# Ставит заголовки под ядро $1. 0 — каталог build для него появился.
ensure_headers() {
  local k="$1" pkg
  [[ -d "$KMODS_DIR/$k/build" ]] && return 0
  while read -r pkg; do
    apt_install "$pkg" >/dev/null 2>&1 || continue
    [[ -d "$KMODS_DIR/$k/build" ]] && return 0
  done < <(headers_candidates "$k")
  [[ -d "$KMODS_DIR/$k/build" ]]
}

# Установленные ядра (есть vmlinuz), от старых к новым — по версии, не по алфавиту.
installed_kernels() {
  local k
  for k in "$KMODS_DIR"/*/; do
    k=${k%/}; k=${k##*/}
    [[ -e "/boot/vmlinuz-$k" ]] && echo "$k"
  done | sort -V
}

secure_boot_on() {
  command -v mokutil &>/dev/null && mokutil --sb-state 2>/dev/null | grep -qi enabled
}

# ── systemd ───────────────────────────────────────────────
# В читающем вызове API (API_RO) состояния служб опрошены заранее, все разом
# (_ua_prefetch): сводки спрашивают одни и те же службы по нескольку раз и в
# подпроцессах $(…), где запомненное не возвращается, — а каждый systemctl на
# слабом VPS стоит десятки миллисекунд
declare -gA _UA_MEMO=()
unit_active() {
  if [[ -n "${API_RO:-}" && -n "${_UA_MEMO[$1]:-}" ]]; then [[ "${_UA_MEMO[$1]}" == active ]]; return; fi
  systemctl is-active --quiet "$1" 2>/dev/null
}
# Читающий вызов: что сводки спрашивают по многу раз — один раз заранее, в этой
# оболочке (подпроцессы $(…) получают готовое). Только нужное команде:
# units — службы, markers — метки awg0.conf, kernel — ядро и модуль,
# clients — имена и адреса клиентов, wgobf — настройки обфускатора и службы
# его профилей (после units)
_api_ro_prefetch() {  # units|markers|kernel|clients|wgobf...
  local w
  [[ -n "${API_RO:-}" ]] || return 0
  for w in "$@"; do
    case "$w" in
      units) _ua_prefetch ;; markers) _conf_markers_load ;; kernel) _kfacts_load ;; clients) _cni_load ;;
      wgobf) _wgobf_prefetch ;;
    esac
  done
  return 0
}

_ua_prefetch() {  # → _UA_MEMO по службам awg2 (один systemctl)
  local i units=() states=()
  [[ -n "${API_RO:-}" ]] || return 0
  (( ${#_UA_MEMO[@]} )) && return 0
  units=("$BOT_UNIT" "$WEB_UNIT" "$XRAY_UNIT" "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$T2S_UNIT" "$EXITS_UNIT"
         "$EXITS_HEALTH_UNIT" "$EXITS_HEALTH_TIMER" "$DNS_UNIT" "$DNS_SOCKET" "$WGOBF_UNIT" awg-warp-healthcheck.timer
         awg-dns-healthcheck.timer "$ANTISCAN_UNIT" "$VKBLOCK_UNIT" "$RUBLOCK_UNIT" "$SMTPBLOCK_UNIT"
         "$RUDIRECT_UNIT" "$TUNFAIL_UNIT")
  mapfile -t states < <(systemctl is-active "${units[@]}" 2>/dev/null)
  (( ${#states[@]} == ${#units[@]} )) || return 0
  for i in "${!units[@]}"; do _UA_MEMO[${units[$i]}]="${states[$i]}"; done
}
_ua_more() {  # служба... → в _UA_MEMO одним systemctl (службы профилей обфускатора)
  local i states=() units=("$@")
  [[ -n "${API_RO:-}" ]] && (( ${#units[@]} )) || return 0
  mapfile -t states < <(systemctl is-active "${units[@]}" 2>/dev/null)
  (( ${#states[@]} == ${#units[@]} )) || return 0
  for i in "${!units[@]}"; do _UA_MEMO[${units[$i]}]="${states[$i]}"; done
}
unit_enabled() { systemctl is-enabled --quiet "$1" 2>/dev/null; }

# write_unit ИМЯ < содержимое — пишет /etc/systemd/system/ИМЯ и перечитывает.
write_unit() {
  write_file "/etc/systemd/system/$1" 644 && systemctl daemon-reload
}
unit_file_exists() { [[ -f "/etc/systemd/system/$1" ]]; }
# В файле юнита есть строка (юнит из прежней версии — переписать)
unit_file_has() { grep -qF -- "$2" "/etc/systemd/system/$1" 2>/dev/null; }

# Таймер в состоянии «active (elapsed)» больше не сработает никогда, хотя
# is-active отвечает «active». Так глох таймер сроков и лимитов (v1.2.0-1.2.2):
# с Persistent=true systemd при старте таймера берёт время прошлого запуска
# из метки в /var/lib/systemd/timers, считает OnBootSec прошедшим, а
# OnUnitActiveSec отсчитывать не от чего — служба после переустановки ещё не
# запускалась. Такой таймер — перезапустить без метки: сработает сразу,
# дальше по расписанию.
timer_heal() {
  local u st
  for u in "$@"; do
    st=$(systemctl show -p SubState --value "$u" 2>/dev/null)
    [[ "$st" == waiting || "$st" == running ]] && continue
    rm -f "/var/lib/systemd/timers/stamp-$u"
    systemctl restart "$u" &>/dev/null || true
  done
}

remove_unit() {
  local u
  for u in "$@"; do
    systemctl disable --now "$u" >/dev/null 2>&1 || true
    systemctl reset-failed "$u" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$u" "/var/lib/systemd/timers/stamp-$u"
  done
  systemctl daemon-reload 2>/dev/null || true
}

# Сторож блок-листа (антисканер, VK, РФ, порт 25): таймер молчит дольше трёх
# часов (сброшен, заглох) или не запускался вовсе — включение оборвалось раньше
# автозапуска, и после перезагрузки защиты не было бы. Служба и таймер — заново.
# Включают прямо сейчас (настройки моложе 10 минут) — не мешать.
blocklist_watchdog() {  # отметка_таймера настройки служба таймер функция_записи_служб
  local now seen
  now=$(date +%s)
  seen=$(stat -c %Y "$1" 2>/dev/null || echo 0)
  (( now - seen < 10800 )) && return 0
  (( seen == 0 && now - $(stat -c %Y "$2" 2>/dev/null || echo 0) < 600 )) && return 0
  touch "$1"
  if (( seen == 0 )); then "$5" &>/dev/null || return 0; fi
  systemctl enable "$3" "$4" &>/dev/null || true
  timer_heal "$4"
  systemctl start --no-block "${4%.timer}.service" &>/dev/null || true
}

# ── sysctl ────────────────────────────────────────────────
# net.ipv4.ip_forward=1 сейчас и после перезагрузки. В Ubuntu 26.04 нет
# /etc/sysctl.conf — пишем drop-in, но уважаем строку, если она уже там.
ip_forward_enable() {
  local re='^[[:space:]]*net\.ipv4\.ip_forward[[:space:]]*=[[:space:]]*1'
  sysctl -qw net.ipv4.ip_forward=1 2>/dev/null || echo 1 > /proc/sys/net/ipv4/ip_forward 2>/dev/null || true
  grep -qsE "$re" /etc/sysctl.conf /etc/sysctl.d/*.conf && return 0
  echo "net.ipv4.ip_forward=1" | write_file "$SYSCTL_FORWARD_FILE" 644
}

rp_filter_loose() {
  local dev
  for dev in "$@"; do sysctl -qw "net.ipv4.conf.${dev}.rp_filter=2" >/dev/null 2>&1 || true; done
}

# ── iptables ──────────────────────────────────────────────
# ipt_add [-t табл] ЦЕПЬ правило... — добавить в конец, если такого нет.
ipt_add() {
  local t=filter
  [[ "$1" == -t ]] && { t="$2"; shift 2; }
  local chain="$1"; shift
  iptables -t "$t" -C "$chain" "$@" 2>/dev/null || iptables -t "$t" -A "$chain" "$@"
}

# ipt_ins — то же, но вставить первым (для ACCEPT перед чужими DROP).
ipt_ins() {
  local t=filter
  [[ "$1" == -t ]] && { t="$2"; shift 2; }
  local chain="$1"; shift
  iptables -t "$t" -C "$chain" "$@" 2>/dev/null || iptables -t "$t" -I "$chain" 1 "$@"
}

# ipt_del — удалить все копии правила.
ipt_del() {
  local t=filter guard=0
  [[ "$1" == -t ]] && { t="$2"; shift 2; }
  local chain="$1"; shift
  while (( guard++ < 64 )) && iptables -t "$t" -D "$chain" "$@" 2>/dev/null; do :; done
  return 0
}

# Удалить все правила таблицы с комментарием, начинающимся с $2.
# iptables-save выдаёт правило одной строкой (iptables -S на nft-бэкенде
# длинные правила переносит). Комментарий с символами вне [A-Za-z0-9_-]
# (например «awg-cascade:udp-443») он берёт в кавычки — поэтому строку
# разбирает xargs, который кавычки понимает, а не word splitting.
ipt_del_tagged() { ipt_del_grep "$1" "--comment \"?${2}"; }

# Удалить все правила таблицы $1, строка которых в iptables-save
# совпадает с расширенным регулярным выражением $2.
ipt_del_grep() {
  local t="$1" re="$2" rule
  while IFS= read -r rule; do
    printf '%s\n' "${rule/#-A /-D }" | xargs iptables -t "$t" 2>/dev/null || true
  done < <(iptables-save -t "$t" 2>/dev/null | grep -E -- "^-A .*${re}" || true)
}

# Функция выключена — её правила убрать и из сохранённых iptables-persistent:
# при загрузке набора ipset уже нет, и iptables-restore отверг бы файл целиком —
# сервер стартовал бы вовсе без своих правил; а DNAT и DROP без набора воскресли бы.
fw_saved_forget() {  # метка…
  local f tag re=""
  for tag in "$@"; do re+="${re:+|}$tag"; done
  re="^(\\[[0-9:]+\\] )?-A .*--comment \"?($re)\"?( |\$)"
  for f in "$FW_SAVED_DIR/rules.v4" "$FW_SAVED_DIR/rules.v6"; do
    [[ -f "$f" ]] && grep -qE -- "$re" "$f" || continue
    { grep -vE -- "$re" "$f" || true; } | write_file "$f" "$(stat -c %a "$f")" \
      && log_info "сохранённые правила $f: убраны строки ($*)"
  done
  return 0
}

# ipt_del_tagged для ip6tables; ip6tables нет — нечего и снимать.
ip6t_del_tagged() {
  local t="$1" re="--comment \"?${2}" rule
  command -v ip6tables &>/dev/null || return 0
  while IFS= read -r rule; do
    printf '%s\n' "${rule/#-A /-D }" | xargs ip6tables -t "$t" 2>/dev/null || true
  done < <(ip6tables-save -t "$t" 2>/dev/null | grep -E -- "^-A .*${re}" || true)
}

# ── UFW ───────────────────────────────────────────────────
# LC_ALL=C: ufw переводит вывод («Состояние: активен») — на русской локали
# Тулза считала бы его выключенным и не открывала бы ни один порт.
ufw_active() { command -v ufw &>/dev/null && LC_ALL=C ufw status 2>/dev/null | grep -qiE '^Status:[[:space:]]*active'; }

ufw_allow() {  # порт/протокол комментарий
  ufw_active || return 0
  LC_ALL=C ufw allow "$1" comment "$2" >/dev/null 2>&1
}

# Порт в UFW одним вызовом ufw (он на Python — каждый вызов ~0,1-0,3 с):
# off — UFW нет или выключен, open — разрешающее правило на порт есть, closed — нет
# Второй аргумент — уже полученный вывод ufw_status_text: несколько портов — один вызов ufw.
ufw_port_state() {  # порт/протокол, как пишет ufw status: 51820/udp [вывод ufw status]
  local out
  if (( $# > 1 )); then out="$2"; else out=$(ufw_status_text); fi
  grep -qiE '^Status:[[:space:]]*active' <<< "$out" || { echo off; return 0; }
  if grep -qE "^$1[[:space:]]+ALLOW" <<< "$out"; then echo open; else echo closed; fi
}

# В читающем вызове API — с диска, пока те же настройки и правила UFW: их ufw
# status и показывает (включён ли — ENABLED в ufw.conf, правила — user*.rules)
UFW_FILES="/etc/ufw/ufw.conf /etc/ufw/user.rules /etc/ufw/user6.rules /etc/default/ufw"
ufw_status_text() {
  command -v ufw &>/dev/null || return 0
  fcache ufw "$UFW_FILES" _ufw_status 2>/dev/null
  return 0
}
_ufw_status() { LC_ALL=C ufw status; }

# Открыть порт службы с сообщением; UFW выключен — молча ничего.
ufw_open() {  # порт/протокол комментарий
  ufw_active || return 0
  ufw_allow "$1" "$2" && ok "UFW: открыт $1"
}

# Политика FORWARD в UFW: DROP оставит клиентов VPN без интернета, если
# правил ACCEPT туннеля в цепочке не окажется (ufw с MANAGE_BUILTINS=yes,
# iptables -F) — для серверов с VPN ставим ACCEPT, как делает сам wg-quick.
ufw_forward_accept() {
  ufw_active || return 0
  grep -q '^DEFAULT_FORWARD_POLICY="DROP"' "$UFW_DEFAULTS" 2>/dev/null || return 0
  sed -i 's/^DEFAULT_FORWARD_POLICY=.*/DEFAULT_FORWARD_POLICY="ACCEPT"/' "$UFW_DEFAULTS" || return 1
  LC_ALL=C ufw reload &>/dev/null || true
  info "UFW: DEFAULT_FORWARD_POLICY=ACCEPT (нужно для выхода клиентов в интернет)"
}

# Снять правила UFW с комментарием ровно $1. ufw_delete_matching ищет подстроку —
# «awg-web» (веб-панель) задевал и «awg-webapp» (порт Mini App).
ufw_delete_comment() {
  command -v ufw &>/dev/null || return 0
  local n guard=0
  while (( guard++ < 64 )); do
    n=$(LC_ALL=C ufw status numbered 2>/dev/null | awk -v c="$1" '{
          s = $0; sub(/[ \t]+$/, "", s); i = index(s, "# ")
          if (i && substr(s, i + 2) == c && match(s, /^\[ *[0-9]+ *\]/)) {
            n = substr(s, 2, RLENGTH - 2); gsub(/ /, "", n); print n; exit } }')
    [[ -n "$n" ]] || break
    LC_ALL=C ufw --force delete "$n" >/dev/null 2>&1 || break
  done
}

# Снять все правила UFW, в комментарии которых есть $1.
ufw_delete_matching() {
  command -v ufw &>/dev/null || return 0
  local n guard=0
  while (( guard++ < 64 )); do
    n=$(LC_ALL=C ufw status numbered 2>/dev/null | grep -F -- "$1" | head -1 | grep -oE '^\[ *[0-9]+ *\]' | tr -d '[] ')
    [[ -n "$n" ]] || break
    LC_ALL=C ufw --force delete "$n" >/dev/null 2>&1 || break
  done
}
