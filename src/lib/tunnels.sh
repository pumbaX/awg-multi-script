# Общее для туннелей: загрузка релизов, списки клиентов, маршрутизация,
# взаимоисключение и аварийный сброс.
#
# Схема у всех туннелей одна: трафик выбранных клиентов уходит в свою
# таблицу маршрутизации (ip rule from <клиент> lookup N), где маршрут по
# умолчанию ведёт в интерфейс туннеля. Трафик самого сервера и SSH идут
# напрямую — main-таблица не трогается. Таблицы: 100 tun2socks, 200 WARP,
# 201 Xray, 202 AWG exit-ноды (210-249 — персональные ноды клиентов).
# Одновременно активен только один из WARP / Xray / tun2socks / exit-нод.

# ── Загрузка релизов ──────────────────────────────────────
# GitHub в части сетей режут — пробуем зеркала. Файл потом запускается от
# root, поэтому проверяем, что пришёл именно архив/бинарь, а не HTML-заглушка.
# Зеркало — чужой сервер и может отдать что угодно: его файл сверяется с
# суммой из GH_PINS или из API GitHub (спрашивается напрямую — он часто
# доступен и там, где сами файлы релизов режут). Итог — в GH_CHECK: direct —
# прямо с GitHub, sum — с зеркала, сумма совпала, none — сверить было не с чем.
GH_CHECK=""
gh_fetch() {  # url файл мин_размер zip|elf|any
  local url="$1" dest="$2" min="${3:-100000}" kind="${4:-any}" mp sz want="" asked=""
  GH_CHECK=""
  for mp in "${GH_MIRRORS[@]}"; do
    if [[ -n "$mp" && -z "$asked" ]]; then
      asked=1
      want="${GH_PINS[${url##*/}]:-}"
      [[ -n "$want" ]] || read -r want url < <(_gh_digest "$url")
    fi
    rm -f "$dest"
    curl -4 -fsSL --connect-timeout 8 --max-time 180 --retry 2 "${mp}${url}" -o "$dest" 2>/dev/null || continue
    sz=$(stat -c%s "$dest" 2>/dev/null || echo 0)
    (( sz >= min )) || continue
    case "$kind" in
      zip) [[ "$(head -c2 "$dest")" == PK ]] || continue ;;
      elf) head -c4 "$dest" | grep -q $'\x7fELF' || continue ;;
    esac
    if [[ -z "$mp" ]]; then GH_CHECK=direct
    elif [[ "$want" == - ]]; then GH_CHECK=none
    elif sha256_check "$dest" "$want"; then GH_CHECK=sum
    else warn "Зеркало ${mp#https://} отдало не тот файл (сумма не совпала) — пропускаю"; continue; fi
    return 0
  done
  rm -f "$dest"
  return 1
}

# Сумма файла релиза из API GitHub (без зеркал) → «sha256 ссылка». Ссылка — на
# тот самый тег: latest у зеркала бывает вчерашним. Не узнать — «- ссылка».
_gh_digest() {  # url
  local tag="" sum="" ref
  if [[ "$1" =~ ^https://github\.com/([^/]+/[^/]+)/releases/(latest)?/?download/(([^/]+)/)?([^/]+)$ ]]; then
    ref="${BASH_REMATCH[2]:-tags/${BASH_REMATCH[4]}}"
    set -- "$1" "${BASH_REMATCH[1]}" "${BASH_REMATCH[5]}"
    read -r tag sum < <(curl -4 -fsSL --connect-timeout 8 --max-time 20 \
      "https://api.github.com/repos/$2/releases/$ref" 2>/dev/null | py gh-digest "$3" 2>/dev/null)
    [[ -n "$sum" ]] && { echo "$sum https://github.com/$2/releases/download/$tag/$3"; return 0; }
  fi
  echo "- $1"
}

# Файл с зеркала, сверить который не вышло, — сказать об этом
gh_check_note() {  # что скачано
  if [[ "$GH_CHECK" == none ]]; then
    warn "$1 — с зеркала: GitHub с сервера недоступен, контрольную сумму сверить не с чем"
  fi
  return 0
}

# 0 — совпало, 1 — не совпало, 2 — сверять не с чем.
sha256_check() {
  local f="$1" want="${2,,}"
  [[ "$want" =~ ^[0-9a-f]{64}$ && -f "$f" ]] || return 2
  [[ "$(sha256sum "$f" | cut -d' ' -f1)" == "$want" ]]
}

gh_latest_tag() {  # owner/repo
  GIT_TERMINAL_PROMPT=0 timeout 20 git ls-remote --tags --refs "https://github.com/$1.git" 2>/dev/null \
    | sed -n 's#.*refs/tags/##p' | grep -E '^v?[0-9]+\.[0-9]+' | sort -V | tail -1
}

go_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo amd64 ;; aarch64|arm64) echo arm64 ;;
    armv7l|armv7) echo armv7 ;; *) echo "" ;;
  esac
}

# ── Списки клиентов туннеля ───────────────────────────────
# Файл — по адресу клиента на строку (у exit-нод — «адрес|нода»).
# Файла нет — туннель ещё ни разу не включали: при первом включении в него
# попадают все клиенты. Пустой файл — все сознательно выключены.
peers_has() { [[ -f "$1" ]] && grep -qE "^${2//./\\.}(\||$)" "$1"; }

peers_add() {  # файл ip [значение строки]
  mkdir -p "$(dirname "$1")"
  peers_del "$1" "$2"
  echo "${3:-$2}" >> "$1"
}

peers_del() {
  [[ -f "$1" ]] || return 0
  grep -vE "^${2//./\\.}(\||$)" "$1" > "$1.tmp" || true
  mv -f "$1.tmp" "$1"
}

# Убрать адреса, которых больше нет среди клиентов.
peers_sync() {
  local f="$1" live line
  [[ -f "$f" ]] || return 0
  live=" $(clients_name_ip | cut -d'|' -f2 | tr '\n' ' ') "
  while IFS= read -r line; do
    [[ -n "$line" && "$live" == *" ${line%%|*} "* ]] && echo "$line"
  done < "$f" > "$f.tmp" || true
  mv -f "$f.tmp" "$f"
}

# Все клиенты через туннель; строки «IP|выход» (свой выход Xray) остаются.
peers_all() {  # файл
  local ip
  mkdir -p "$(dirname "$1")"
  clients_name_ip | cut -d'|' -f2 | while IFS= read -r ip; do
    grep -E "^${ip//./\\.}(\||$)" "$1" 2>/dev/null | head -1 | grep . || echo "$ip"
  done > "$1.new"
  mv -f "$1.new" "$1"
}

# Свои выходы клиентов Xray живут в конфиге самого Xray (правила по адресу):
# изменились — без пересборки конфига клиент оставался на прежнем выходе,
# хотя список показывал «по умолчанию» или «напрямую».
# Клиенты обфускатора со своим выходом — в «.wgobf» рядом.
_xray_outs() { grep -hF '|' "$XRAY_PEERS" "$XRAY_PEERS.wgobf" 2>/dev/null | sort; }
_xray_outs_apply() {  # прежний вывод _xray_outs
  [[ "$(_xray_outs)" != "$1" ]] && _xray_enabled || return 0
  _xray_prepare || return 1
  xray_is_up || return 0          # упал — сторож поднимет уже с этим конфигом
  info "Перезапускаю туннель"; xray_restart
}

peers_seed() {
  [[ -f "$1" ]] && return 0
  mkdir -p "$(dirname "$1")"
  clients_name_ip | cut -d'|' -f2 > "$1"
}

# Клиент удалён — убрать его из всех туннелей и снять его правила. Свой выход
# Xray живёт ещё и в конфиге Xray: без пересборки он достался бы следующему
# клиенту с тем же адресом. При удалении пачкой (XRAY_OUTS_DEFER) Xray
# пересобирает вызывающий — один раз на всех.
tunnel_peers_forget() {  # ip
  local outs
  outs=$(_xray_outs)
  _tunnel_peer_drop "$1"
  [[ -n "${XRAY_OUTS_DEFER:-}" ]] || _xray_outs_apply "$outs" || true
}
_tunnel_peer_drop() {  # ip
  local ip="$1" f
  for f in "$WARP_PEERS" "$XRAY_PEERS" "$T2S_PEERS" "$EXITS_PEERS"; do peers_del "$f" "$ip"; done
  while ip rule del from "$ip" 2>/dev/null; do :; done
}

# ── Маршрутизация ─────────────────────────────────────────
# Функции ниже работают и в служебных скриптах (emit_script), поэтому
# опираются только на константы и базовые помощники.
RT_FUNCS=(valid_ip valid_cidr conf_iface_get server_net ipt_add ipt_ins ipt_del
          ipt_del_grep ipt_del_tagged rp_filter_loose rt_local_rule rt_fw_up rt_fw_down rt_up rt_down
          rt_rules_clear rt_rules_want rt_rules_sync rt_rules_file rt_live_drop rt_held rt_fail_name rt_fail_mode rt_fail_route rt_tunnel_on rt_table_live rt_release_held
          RT_LOCAL_PRIO SERVER_CONF AWG_IF WGOBF_IF WGOBF_STATE TUNFAIL_CONF TUNFAIL_LOG WARP_STATE XRAY_STATE
          EXITS_STATE T2S_UNIT T2S_TABLE WARP_TABLE XRAY_TABLE EXITS_TABLE EXITS_TABLE_BASE EXITS_TABLE_MAX)

# ── Если туннель упал ─────────────────────────────────────
# Режим на туннель (TUNFAIL_CONF «warp=block»): direct — как раньше, упавший
# туннель отпускает клиентов напрямую, с адреса сервера; block — клиенты
# остаются в таблице туннеля, где под основным маршрутом лежит «недоступно»
# (metric 4096): пока туннель лежит, их трафик никуда не уходит, кроме «РФ
# напрямую» (правило 90 — раньше таблиц туннелей). Выключенный руками туннель
# отпускает клиентов в любом режиме: его состояния к этому моменту уже нет.
rt_fail_name() {  # таблица → warp|xray|t2s|exits
  case "$1" in
    "$T2S_TABLE") echo t2s ;; "$WARP_TABLE") echo warp ;; "$XRAY_TABLE") echo xray ;; *) echo exits ;;
  esac
}

rt_fail_mode() {  # таблица|имя → direct|block
  local n="$1"
  [[ "$n" =~ ^[0-9]+$ ]] && n=$(rt_fail_name "$1")
  [[ "$(sed -n "s/^$n=//p" "$TUNFAIL_CONF" 2>/dev/null | tail -1)" == block ]] && echo block || echo direct
}

# «Недоступно» под основным маршрутом — в режиме block, иначе снять.
rt_fail_route() {  # таблица
  if [[ "$(rt_fail_mode "$1")" == block ]]; then
    ip route replace unreachable default metric 4096 table "$1"
  else
    ip route del unreachable default metric 4096 table "$1" 2>/dev/null || true
  fi
  return 0
}

# Туннель включён (а не выключен руками) — по его состоянию.
rt_tunnel_on() {  # таблица
  case "$1" in
    "$WARP_TABLE") [[ -f "$WARP_STATE" ]] ;;
    "$XRAY_TABLE") [[ -f "$XRAY_STATE" ]] ;;
    "$T2S_TABLE") systemctl is-enabled --quiet "$T2S_UNIT" 2>/dev/null ;;
    *) [[ "$(head -1 "$EXITS_STATE" 2>/dev/null)" == active ]] ;;
  esac
}

# В таблице есть живой маршрут. Не «… | grep -q»: при pipefail ранний выход grep — SIGPIPE у ip и ложное «нет»
rt_table_live() { grep -q ' dev ' <<< "$(ip route show table "$1" 2>/dev/null)"; }

# Поднимается туннель — снять «удержание» лежащих: их правила (приоритет у
# каждого свой) иначе перехватили бы клиентов в «недоступно».
rt_release_held() {  # таблица, которую не трогать
  local t
  for t in $(ip rule show 2>/dev/null | awk '$(NF - 1) == "lookup" {print $NF}' | sort -u); do
    [[ "$t" =~ ^[0-9]+$ && "$t" != "$1" ]] || continue
    (( t == T2S_TABLE || t == WARP_TABLE || t == XRAY_TABLE || t == EXITS_TABLE \
       || (t >= EXITS_TABLE_BASE && t <= EXITS_TABLE_MAX) )) || continue
    (( $1 == EXITS_TABLE && t >= EXITS_TABLE_BASE && t <= EXITS_TABLE_MAX )) && continue
    rt_table_live "$t" && continue
    rt_rules_clear "$t"
    ip route flush table "$t" 2>/dev/null || true
  done
  return 0
}

# До первого отказа ip: правил бывает больше сотен (клиенты AWG и обфускатора),
# предел — только от зацикливания
rt_rules_clear() {  # таблица
  local guard=0
  while (( guard++ < 5000 )) && ip rule del lookup "$1" 2>/dev/null; do :; done
}

# Таблица удерживает клиентов упавшего туннеля: под маршрутом (или вместо него)
# «недоступно» (режим «блокировать»)
rt_held() { [[ "$(ip route show table "$1" 2>/dev/null)" == *"unreachable default"* ]]; }

# Живой маршрут по умолчанию — прочь, «недоступно» под ним остаётся: ip route
# flush снимал бы и его, и клиенты на миг уходили бы напрямую
rt_live_drop() {  # таблица
  local guard=0
  while (( guard++ < 16 )) && rt_table_live "$1" && ip route del unicast default table "$1" 2>/dev/null; do :; done
  return 0
}

# Клиенты списка («IP» или «IP|выход» в строке) → строки «адрес таблица». Рядом —
# «<список>.wgobf»: клиенты WG + обфускатора (wgobf0), уведённые в тот же
# туннель. Отдельный файл — синхронизация со списком клиентов AWG его не трогает.
rt_rules_want() {  # файл таблица
  local f line ip
  for f in "$1" "$1.wgobf"; do
    [[ -f "$f" ]] || continue
    while IFS= read -r line || [[ -n "$line" ]]; do
      ip="${line%%|*}"; ip="${ip//[[:space:]]/}"
      valid_ip "$ip" && echo "$ip $2"
    done < "$f"
  done
  return 0
}

# Правила таблиц $2… — ровно по списку «адрес|подсеть таблица» (stdin): сначала
# добавляются недостающие, потом снимаются лишние. Снятые все разом и
# поставленные заново на время пересборки пускали бы клиентов напрямую.
# RT_ADDED — сколько правил добавлено; 1 — какое-то не встало.
RT_ADDED=0
rt_rules_sync() {  # приоритет таблица...
  local prio="$1" tables rules line n src t k rc=0 out guard
  local -A want=() have=()
  shift
  tables=" $* "
  RT_ADDED=0
  while read -r src t; do [[ -n "$src" && -n "$t" ]] && want["$prio $src $t"]=1; done
  rules=$(ip rule show 2>/dev/null)
  local extra=()
  while IFS= read -r line; do
    [[ "$line" =~ ^([0-9]+):[[:space:]]+(.*[^[:space:]])[[:space:]]*$ ]] || continue
    n="${BASH_REMATCH[1]}"; k="${BASH_REMATCH[2]}"
    t="${k##* }"
    [[ "$k" == *"lookup $t" && "$tables" == *" $t "* ]] || continue
    if [[ "$k" =~ ^from\ ([0-9./]+)\ lookup\ [0-9]+$ ]]; then src="${BASH_REMATCH[1]}"; else src=""; fi
    if [[ -n "$src" && -n "${want["$n $src $t"]:-}" && -z "${have["$n $src $t"]:-}" ]]; then have["$n $src $t"]=1
    else extra+=("$n $k"); fi
  done <<< "$rules"
  for k in "${!want[@]}"; do
    [[ -z "${have["$k"]:-}" ]] || continue
    read -r n src t <<< "$k"
    if out=$(ip rule add from "$src" lookup "$t" priority "$n" 2>&1); then RT_ADDED=$((RT_ADDED + 1))
    elif [[ "$out" != *"File exists"* ]]; then echo "${out:-правило $src → $t не встало}" >&2; rc=1; fi
  done
  for k in "${extra[@]}"; do
    # shellcheck disable=SC2086  # «from … lookup …» — слова команды ip
    ip rule del ${k#* } priority "${k%% *}" 2>/dev/null || true
  done
  return "$rc"
}

# Правила «адрес → таблица» — по списку клиентов
rt_rules_file() {  # файл таблица
  rt_rules_sync "$2" "$2" < <(rt_rules_want "$1" "$2") || true
}

# Трафик к самим клиентам VPN (подсети awg0 и wgobf0) — по main, мимо таблиц
# туннелей: иначе клиент в туннеле не достучится до соседа, а ответ соседу
# уйдёт в туннель. suppress_prefixlength 0 — маршрут по умолчанию из main не
# берётся: нет интерфейса клиентов — пакет идёт дальше по правилам, как раньше.
rt_local_rule() {  # подсеть...
  local net rules
  rules=$(ip rule show 2>/dev/null)
  for net in "$@"; do
    valid_cidr "$net" || continue
    [[ "$rules" == *"to $net lookup main suppress_prefixlength 0"* ]] && continue
    ip rule add to "$net" lookup main suppress_prefixlength 0 priority "$RT_LOCAL_PRIO" || true
  done
  return 0
}

# NAT и FORWARD между awg0 и туннелем. Правила помечены «awg2-tun-<dev>».
rt_fw_up() {  # устройство [nonat]
  local dev="$1" net wnet tag="awg2-tun-$1"
  net=$(server_net) || return 1
  # Подсеть WG + обфускатора: его MASQUERADE («всё, что не в wgobf0») стоит в конце
  wnet=$(sed -n 's/^NET=//p' "$WGOBF_STATE" 2>/dev/null | head -1)
  valid_cidr "$wnet" || wnet=""
  rt_local_rule "$net" "$wnet"
  # nonat — устройство должно видеть адреса клиентов (inbound tun Xray
  # выбирает выход клиента по его адресу); клиентам обфускатора — RETURN до их NAT
  if [[ "${2:-}" == nonat ]]; then
    ipt_del -t nat POSTROUTING -s "$net" -o "$dev" -j MASQUERADE -m comment --comment "$tag"
    [[ -z "$wnet" ]] || ipt_ins -t nat POSTROUTING -s "$wnet" -o "$dev" -j RETURN -m comment --comment "$tag"
  else
    ipt_add -t nat POSTROUTING -s "$net" -o "$dev" -j MASQUERADE -m comment --comment "$tag"
    [[ -z "$wnet" ]] || ipt_del -t nat POSTROUTING -s "$wnet" -o "$dev" -j RETURN -m comment --comment "$tag"
  fi
  ipt_ins FORWARD -i "$AWG_IF" -o "$dev" -j ACCEPT -m comment --comment "$tag"
  ipt_ins FORWARD -i "$dev" -o "$AWG_IF" -j ACCEPT -m comment --comment "$tag"
  # MSS по MTU маршрута: у туннеля MTU меньше, а ICMP «нужна фрагментация»
  # до клиента доходит не всегда — без клампа крупные TCP-сессии виснут.
  ipt_add -t mangle FORWARD -o "$dev" -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu -m comment --comment "$tag"
  ipt_add -t mangle FORWARD -i "$dev" -o "$AWG_IF" -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu -m comment --comment "$tag"
  # Клиенты WG + обфускатора в этом туннеле: NAT и FORWARD для wgobf0 ставит
  # он сам («всё, что не в wgobf0»), здесь — только MSS на обратном пути
  ipt_add -t mangle FORWARD -i "$dev" -o "$WGOBF_IF" -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu -m comment --comment "$tag"
  # Обратная проверка пути для адреса клиента ведёт в таблицу туннеля, а не
  # на awg0 — строгий rp_filter такие пакеты молча дропает.
  rp_filter_loose "$dev" "$AWG_IF" "$WGOBF_IF"
}

# Снимает правила и этой версии, и прежних (те ставились без метки).
rt_fw_down() {  # устройство
  local dev="$1" net t
  for t in nat filter mangle; do ipt_del_tagged "$t" "awg2-tun-$dev"; done
  net=$(server_net 2>/dev/null) || net=""
  if [[ -n "$net" ]]; then
    ipt_del -t nat POSTROUTING -s "$net" -o "$dev" -j MASQUERADE
    ipt_del FORWARD -i "$AWG_IF" -o "$dev" -j ACCEPT
    ipt_del FORWARD -i "$dev" -o "$AWG_IF" -j ACCEPT
  fi
  ipt_del_grep mangle "-o $dev .*TCPMSS"
  ipt_del_grep mangle "-i $dev .*TCPMSS"
  ipt_del FORWARD -p tcp --tcp-flags SYN,RST SYN -o "$AWG_IF" -j TCPMSS --clamp-mss-to-pmtu
  return 0
}

# rt_up УСТРОЙСТВО ТАБЛИЦА ФАЙЛ_КЛИЕНТОВ|- [SRC]
# «-» вместо файла — вся подсеть клиентов (как у tun2socks).
rt_up() {  # устройство таблица peers|- [src] [nonat]
  local dev="$1" table="$2" peers="$3" src="${4:-}" net rc=0
  net=$(server_net) || return 1
  if [[ -n "$src" ]]; then
    ip route replace default dev "$dev" src "$src" table "$table" || return 1
  else
    ip route replace default dev "$dev" table "$table" || return 1
  fi
  rt_fail_route "$table"
  # NAT и FORWARD — раньше правил: первый пакет клиента не уйдёт в туннель без NAT.
  # Удержание другого туннеля снимается последним — клиенты уже в этом
  rt_fw_up "$dev" "${5:-}" || rc=1
  if [[ "$peers" == - ]]; then
    rt_rules_sync "$table" "$table" <<< "$net $table" || return 1
  else
    rt_rules_file "$peers" "$table"
  fi
  rt_release_held "$table"
  return "$rc"
}

rt_down() {  # устройство таблица
  # Режим block и туннель включён — он упал, а не выключен: клиентов не
  # отпускаем, в таблице остаётся только «недоступно»
  if [[ "$(rt_fail_mode "$2")" == block ]] && rt_tunnel_on "$2"; then
    ip route replace unreachable default metric 4096 table "$2" 2>/dev/null || true
    rt_live_drop "$2"
    rt_fw_down "$1"
    mkdir -p "$(dirname "$TUNFAIL_LOG")" 2>/dev/null
    echo "[$(date '+%F %T')] $1 упал — клиенты удержаны до его возврата (режим «блокировать»)" >> "$TUNFAIL_LOG" 2>/dev/null
    return 0
  fi
  rt_rules_clear "$2"
  ip route flush table "$2" 2>/dev/null || true
  rt_fw_down "$1"
}

# ── Состояние и взаимоисключение ──────────────────────────
warp_is_up()  { ip link show "$WARP_IF" &>/dev/null; }
# WARP включён, а туннеля нет: health-check увёл клиентов напрямую или warp0
# не поднялся после перезагрузки. Выключенный руками — не сбой (состояния нет).
warp_failed() { [[ -f "$WARP_STATE" ]] && ! warp_is_up; }
xray_failed() { [[ -f "$XRAY_STATE" ]] && ! xray_is_up; }
xray_is_up()  { ip link show "$XRAY_IF" &>/dev/null || unit_active "$XRAY_UNIT"; }
t2s_is_up()   { unit_active "$T2S_UNIT"; }
exits_is_up() { unit_active "$EXITS_UNIT"; }

# Кто из туннелей уже активен (кроме $1). Пусто — никто.
tunnel_conflict() {
  local me="$1" others=()
  [[ "$me" != warp ]] && warp_is_up && others+=(WARP)
  [[ "$me" != xray ]] && xray_is_up && others+=(Xray)
  [[ "$me" != tun2socks ]] && t2s_is_up && others+=(tun2socks)
  [[ "$me" != exits ]] && exits_is_up && others+=("AWG exit-ноды")
  echo "${others[*]}"
}

tunnel_guard() {  # имя → 1, если занято другим туннелем
  local c
  c=$(tunnel_conflict "$1")
  [[ -z "$c" ]] && return 0
  err "Уже активен туннель: $c — одновременно работает только один"
  info "Выключи его или сделай аварийный сброс (Туннели → Аварийный сброс)"
  return 1
}

# Туннель $1 включился — прежние, что включены, но лежат, выключить совсем: их
# health-check, сторож или автозапуск вернули бы второй туннель поверх этого.
tunnel_fallen_off() {  # warp|xray|tun2socks|exits
  if [[ "$1" != warp && -f "$WARP_STATE" ]]; then info "WARP был включён, но лежал — выключаю"; warp_down quiet; fi
  if [[ "$1" != xray && -f "$XRAY_STATE" ]]; then info "Xray был включён, но не работал — выключаю"; xray_down quiet; fi
  if [[ "$1" != tun2socks ]] && rt_tunnel_on "$T2S_TABLE"; then info "tun2socks был включён, но не работал — выключаю"; t2s_down quiet; fi
  if [[ "$1" != exits ]] && rt_tunnel_on "$EXITS_TABLE"; then info "Exit-ноды были включены, но не работали — выключаю"; exits_down quiet; fi
  return 0
}

# Аварийный сброс: гасит все туннели и возвращает клиентов на прямой
# маршрут. Из настроек ничего не удаляется.
tunnels_panic_reset() {
  local quiet="${1:-}" u net dev
  if [[ "$quiet" != quiet ]]; then
    warn "Все туннели (WARP, Xray, tun2socks, exit-ноды) будут выключены,"
    warn "клиенты пойдут напрямую через сервер. Настройки сохранятся."
    ask_yes "  Продолжить? [Y/n]: " y || return 0
  fi
  # Состояния — раньше остановки и маршрутов: в режиме «блокировать» rt_down
  # и остановка служб иначе удержали бы клиентов включённого туннеля
  # Файл exit-нод — ещё и настройки (основная и запасные, режим): гасим только «включены»
  rm -f "$XRAY_STATE" "$WARP_STATE" "$WARP_STATE.failed"
  [[ -f "$EXITS_STATE" ]] && exits_state_set state inactive
  # Автозапуск тоже снимаем: иначе после перезагрузки туннель вернётся
  for u in "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$XRAY_UNIT" "$T2S_UNIT" "$EXITS_HEALTH_TIMER" "$EXITS_UNIT" \
           awg-usque.service awg-warp.service; do
    systemctl disable --now "$u" &>/dev/null || true
    systemctl reset-failed "$u" &>/dev/null || true
  done
  rt_down "$WARP_IF" "$WARP_TABLE"
  rt_down "$XRAY_IF" "$XRAY_TABLE"
  rt_down "$T2S_IF" "$T2S_TABLE"
  exits_rules_clear
  for dev in "$EXITS_DIR"/awg-exit-*.conf; do
    [[ -f "$dev" ]] && rt_fw_down "$(basename "$dev" .conf)"
  done
  for dev in "$XRAY_IF" "$T2S_IF" "$WARP_IF"; do ip link del "$dev" &>/dev/null || true; done
  net=$(server_net 2>/dev/null) || net=""
  dev=$(uplink_iface 2>/dev/null) || dev=""
  # То же, что ставит PostUp сервера — на случай, если его правила сбиты
  [[ -n "$net" && -n "$dev" ]] && ipt_add -t nat POSTROUTING -s "$net" -o "$dev" -j MASQUERADE
  ipt_ins FORWARD -i "$AWG_IF" -j ACCEPT
  ipt_ins FORWARD -o "$AWG_IF" -j ACCEPT
  ip_forward_enable
  [[ "$quiet" == quiet ]] || ok "Туннели выключены — клиенты идут напрямую"
  log_warn "аварийный сброс туннелей"
}

# ── Выбор клиентов для туннеля ────────────────────────────
# Правила работающего туннеля — по списку. Туннель упал, а его клиенты удержаны
# («блокировать») — тоже: убранный из списка идёт напрямую, добавленный ждёт с остальными.
_tunnel_rules_refresh() {  # файл устройство таблица
  ip link show "$2" &>/dev/null || { rt_tunnel_on "$3" && rt_held "$3"; } || return 0
  rt_rules_file "$1" "$3"
}

# tunnel_client warp|xray ИМЯ|all|none on|off
tunnel_client() {
  local file dev table ip outs
  case "$1" in
    warp) file="$WARP_PEERS"; dev="$WARP_IF"; table="$WARP_TABLE" ;;
    xray) file="$XRAY_PEERS"; dev="$XRAY_IF"; table="$XRAY_TABLE" ;;
    t2s|tun2socks) file="$T2S_PEERS"; dev="$T2S_IF"; table="$T2S_TABLE" ;;
    *) err "Туннель: warp | xray | tun2socks"; return 1 ;;
  esac
  mkdir -p "$(dirname "$file")"
  peers_sync "$file"
  outs=$(_xray_outs)
  # all / none без третьего аргумента — все клиенты; с ним — клиент с таким
  # именем: «tunnels client xray all off» не должно включать всех
  case "$2${3:+|}" in
    all) peers_all "$file" ;;
    none) : > "$file" ;;
    *) ip=$(clients_name_ip | awk -F'|' -v n="$2" '$1 == (n "") {print $2; exit}')
       [[ -n "$ip" ]] || { err "Клиента $2 нет"; return 1; }
       peers_seed "$file"
       if [[ "${3:-on}" == on ]]; then peers_has "$file" "$ip" || peers_add "$file" "$ip"
       else peers_del "$file" "$ip"; fi ;;
  esac
  _tunnel_rules_refresh "$file" "$dev" "$table"
  ok "Клиенты ${1^^}: $(grep -c . "$file" || true) через туннель"
  if [[ "$1" == xray ]]; then _xray_outs_apply "$outs" || return 1; fi
  return 0
}
# tunnel_peers_menu ЗАГОЛОВОК ФАЙЛ УСТРОЙСТВО ТАБЛИЦА
tunnel_peers_menu() {
  local title="$1" file="$2" dev="$3" table="$4" rows=() i c name ip outs
  while true; do
    peers_sync "$file"
    outs=$(_xray_outs)
    mapfile -t rows < <(clients_name_ip)
    (( ${#rows[@]} )) || { warn "Клиентов нет"; return 0; }
    echo ""
    hdr "$title"
    for i in "${!rows[@]}"; do
      name="${rows[$i]%%|*}"; ip="${rows[$i]#*|}"
      if peers_has "$file" "$ip"; then echo -e "  ${G}$((i + 1)))${N} $name ${D}$ip${N}  ${C}через туннель${N}"
      else echo -e "  ${D}$((i + 1))) $name $ip  напрямую${N}"; fi
    done
    echo -e "  ${C}a)${N} Все через туннель"
    echo -e "  ${C}n)${N} Все напрямую"
    echo -e "  ${W}0)${N} ← Назад"
    read_choice c "${C}  Номер — вкл/выкл: ${N}" 0 "${#rows[@]}" 0 "a|n"
    case "$c" in
      0) return 0 ;;
      a) peers_all "$file" ;;
      n) : > "$file" ;;
      *) ip="${rows[$((c - 1))]#*|}"
         if peers_has "$file" "$ip"; then peers_del "$file" "$ip"; else peers_add "$file" "$ip"; fi ;;
    esac
    _tunnel_rules_refresh "$file" "$dev" "$table"
    [[ "$file" == "$XRAY_PEERS" ]] && { _xray_outs_apply "$outs" || true; }
  done
}

# ── Меню ──────────────────────────────────────────────────
_tun_state() {  # функция-проверка «включён» и файлы, по которым «настроен»
  local up="$1" f
  shift
  if "$up"; then echo -e "${G}● включён${N}"; return; fi
  for f in "$@"; do [[ -e "$f" ]] && { echo -e "${D}○ настроен, выключен${N}"; return; }; done
  echo -e "${D}○ не настроен${N}"
}

do_tunnels_menu() {
  local c
  while true; do
    echo ""
    hdr "Туннели и DNS"
    echo -e "  ${C}1)${N} WARP (Cloudflare)   $(_tun_state warp_is_up "$WARP_CONF" "$USQUE_CONF")"
    echo -e "  ${C}2)${N} Xray                $(_tun_state xray_is_up "$XRAY_CONF")"
    echo -e "  ${C}3)${N} tun2socks           $(_tun_state t2s_is_up "$T2S_CONF")"
    echo -e "  ${C}4)${N} AWG exit-ноды       $(_tun_state exits_is_up "$EXITS_DIR"/awg-exit-*.conf)"
    echo -e "  ${C}5)${N} Каскад портов       $(cascade_state_line)"
    echo -e "  ${C}6)${N} Шифрованный DNS     $(dns_state_line)"
    echo -e "  ${C}7)${N} РФ напрямую         $(rudirect_on && echo -e "${G}● включено${N}" || echo -e "${D}○ выключено${N}")"
    echo -e "  ${C}8)${N} Если туннель упал   $(tunfail_any_block && echo -e "${Y}● где-то «блокировать»${N}" || echo -e "${D}○ напрямую (как было)${N}")"
    echo -e "  ${R}9)${N} Аварийный сброс ${D}— все клиенты напрямую${N}"
    echo -e "  ${W}0)${N} ← Назад"
    read_choice c "${C}  Выбор: ${N}" 0 9 0
    case "$c" in
      1) do_warp_menu || true ;;
      2) do_xray_menu || true ;;
      3) do_tun2socks_menu || true ;;
      4) do_exits_menu || true ;;
      5) do_cascade_menu || true ;;
      6) do_dns_menu || true ;;
      7) do_rudirect_menu || true ;;
      8) do_tunfail_menu || true ;;
      9) tunnels_panic_reset || true; pause ;;
      0) return 0 ;;
    esac
  done
}
