# Xray: клиенты AWG выходят через VLESS/VMess/Hysteria2-сервер.
#
# Интерфейс xray0 поднимает сам Xray (inbound tun), а если сборка его не
# умеет — tun2socks поверх SOCKS-входа Xray на 127.0.0.1:10808. Дальше
# маршрутизация одна: клиенты из peers.list → таблица 201 → xray0.
#
# Клиенту можно назначить свой выход: строка «IP|выход» в peers.list, в
# конфиге Xray — правило по адресу клиента (source) перед общим. Адрес
# клиента виден только inbound tun самого Xray — поэтому перед xray0 в этом
# режиме нет NAT; через tun2socks все соединения приходят с 127.0.0.1.
#
# Три постоянных юнита, чтобы туннель переживал перезагрузку:
#   awg-xray.service          — сам Xray;
#   awg-xray-tun.service      — tun2socks (только если нет inbound tun);
#   awg-xray-routing.service  — маршруты клиентов; перед ними проверяет, что
#                               трафик через Xray действительно идёт.

xray_installed() { [[ -x "$XRAY_BIN" && -f "$XRAY_CONF" ]]; }
# Сбой включённого Xray: down — Xray не запущен (xray0 нет); notraffic — запущен,
# но служба маршрутов не дождалась трафика через выход (ссылка устарела, сервер
# выхода лежит) — клиенты Xray не в туннеле. Пока маршруты ждут (при загрузке до
# минуты) — не сбой. Пусто и 1 — сбоя нет или Xray выключен. $XRAY_STATE.fail —
# сбой, записанный при нём самом (что, причина, когда): держится, пока маршруты не
# встанут, — и на время попыток сторожа, иначе бот слал бы «снова работает» зря.
xray_fail() {
  [[ -f "$XRAY_STATE" ]] || return 1
  if [[ -s "$XRAY_STATE.fail" ]] && ! unit_active "$XRAY_ROUTING_UNIT"; then head -1 "$XRAY_STATE.fail"; return 0; fi
  if ! ip link show "$XRAY_IF" &>/dev/null && ! unit_active "$XRAY_UNIT"; then echo down; return 0; fi
  systemctl is-failed --quiet "$XRAY_ROUTING_UNIT" 2>/dev/null && { echo notraffic; return 0; }
  return 1
}
# Почему: «причина (когда)»; пусто — сбоя нет или причина не записана
xray_fail_why() {
  local f="$XRAY_STATE.fail"
  xray_fail >/dev/null && [[ -s "$f" ]] || return 0
  echo "$(sed -n 2p "$f") ($(date -d "@$(sed -n 3p "$f")" '+%d.%m %H:%M' 2>/dev/null))"
}
_xray_fail_set() { printf '%s\n%s\n%s\n' "$1" "$2" "$(date +%s)" > "$XRAY_STATE.fail" 2>/dev/null || true; }  # down|notraffic причина
xray_state_get() { sed -n "s/^$1=//p" "$XRAY_STATE" 2>/dev/null | head -1; }
xray_tags() {
  [[ -f "$XRAY_CONF" ]] || return 1
  if [[ -n "${API_RO:-}" ]]; then
    _xray_facts; (( ${#_XF_TAGS[@]} )) && printf '%s\n' "${_XF_TAGS[@]}"; return 0
  fi
  py xray-tags "$XRAY_CONF" 2>/dev/null
}
# Сводка конфига Xray одним запуском Python (py xray-facts): балансировщик,
# выход по умолчанию, observatory, теги и карточки выходов. Статус звал на это
# по Python на пункт — в API и в текстовом журнале вместе больше десятка, а на
# слабом VPS каждый ~0,1 с. В читающем вызове API (API_RO, конфиг не меняется)
# — один раз на вызов: зови в этой оболочке до подпроцессов $(…) и конвейеров.
# Там же — с диска (pyc), пока конфиг и список подписки те же
_XF_ON=0 _XF_BAL=off _XF_MAIN="" _XF_OBS='{}' _XF_LINE=""
_XF_TAGS=() _XF_OUTS=()
_xray_facts() {
  [[ -n "${API_RO:-}" && "$_XF_ON" == 1 ]] && return 0
  local k v lists
  lists=$(_xsub_lists)
  _XF_ON=1 _XF_BAL=off _XF_MAIN="" _XF_OBS='{}' _XF_LINE="" _XF_TAGS=() _XF_OUTS=()
  [[ -f "$XRAY_CONF" ]] || return 0
  while IFS= read -r v; do
    k=${v%%$'\t'*}; v=${v#*$'\t'}
    case "$k" in
      bal) _XF_BAL=$v ;; main) _XF_MAIN=$v ;; obs) _XF_OBS=$v ;; line) _XF_LINE=$v ;;
      tag) _XF_TAGS+=("$v") ;; out) _XF_OUTS+=("$v") ;;
    esac
  done < <(pyc xray-facts "$XRAY_CONF ${lists//:/ } $XRAY_DIR/check.tsv" xray-facts "$XRAY_CONF" "$lists" \
             "$XRAY_DIR/check.tsv" 2>/dev/null)
  return 0
}
# Версия Xray (26.3.27). Запомнена в $STATE_DIR/xray_ver до смены бинаря:
# сам Xray запускается долго, а статус спрашивает её на каждом открытии
xray_version() {
  local key k v cache="$STATE_DIR/xray_ver"
  key=$(stat -c '%Y:%s:%i' "$XRAY_BIN" 2>/dev/null) || return 0
  if read -r k v 2>/dev/null < "$cache" && [[ "$k" == "$key" && -n "$v" ]]; then echo "$v"; return 0; fi
  v=$("$XRAY_BIN" version 2>/dev/null | head -1 | awk '{print $2}')
  [[ -n "$v" ]] && mkdir -p "$STATE_DIR" && echo "$key $v" > "$cache" 2>/dev/null
  echo "$v"
}
xray_ru_on()     { [[ -f "$XRAY_CONF" ]] && grep -q '"ruleTag": "ru-direct"' "$XRAY_CONF"; }

_xray_asset() {
  case "$(uname -m)" in
    x86_64|amd64) echo Xray-linux-64 ;; aarch64|arm64) echo Xray-linux-arm64-v8a ;;
    armv7l|armv7) echo Xray-linux-arm32-v7a ;; *) echo "" ;;
  esac
}

# Текст ошибки Xray по конфигу. 0 — принят.
# Проверяется копия: формат Xray берёт из расширения (без «.json» отказ
# «Failed to get format»), а inbound tun при проверке создаёт устройство —
# у копии оно своё, иначе при работающем Xray «device or resource busy».
xray_test() {
  local out copy rc=0
  # Не mktmp: xray_test зовут и внутри $(...), где ловушка EXIT не убирает файлы
  copy=$(mktemp --suffix=.json /tmp/awg2.XXXXXX) || return 1
  if py xray-test-copy "${1:-$XRAY_CONF}" "$copy" 2>/dev/null; then
    out=$("$XRAY_BIN" run -test -c "$copy" 2>&1) || rc=1
  else
    out="конфиг Xray — не JSON"; rc=1
  fi
  rm -f "$copy"
  (( rc )) || return 0
  printf '%s\n' "$out" | grep -iE 'failed|error|invalid|unknown|not found|JSON' | head -5
  return 1
}

# Умеет ли бинарь inbound tun. Апстримный XTLS/Xray-core долго его не имел,
# поэтому спрашиваем сам бинарь, а не гадаем по версии.
# Ответ запоминается и в $STATE_DIR/xray_tun до смены бинаря: проба
# запускает сам Xray, а спрашивают её на каждом экране клиента в боте.
_XRAY_TUN=""
xray_tun_supported() {
  local probe key cache="$STATE_DIR/xray_tun"
  if [[ -z "$_XRAY_TUN" ]]; then
    key=$(stat -c '%Y:%s' "$XRAY_BIN" 2>/dev/null || true)
    if [[ -n "$key" && "$(cut -d' ' -f1 "$cache" 2>/dev/null)" == "$key" ]]; then
      _XRAY_TUN=$(cut -d' ' -f2 "$cache")
    else
      _XRAY_TUN=0
      mktmp probe .json || return 1
      py xray-tun-probe "$probe" && xray_test "$probe" >/dev/null && _XRAY_TUN=1
      [[ -n "$key" ]] && mkdir -p "$STATE_DIR" && echo "$key $_XRAY_TUN" > "$cache" 2>/dev/null
    fi
  fi
  [[ "$_XRAY_TUN" == 1 ]]
}

# Кто слушает SOCKS-порт Xray: «имя (pid N)» построчно.
xray_port_owners() {
  ss -lntpH "sport = :${XRAY_SOCKS##*:}" 2>/dev/null \
    | sed -n 's/.*users:(("\([^"]*\)",pid=\([0-9]*\).*/\1 (pid \2)/p' | sort -u || true
}

# ── Установка ─────────────────────────────────────────────
xray_install() {  # [update] — без вопроса обновить уже установленный
  local asset base tmp want rc why chk prev=""
  if xray_installed; then
    info "Установлен: $("$XRAY_BIN" version 2>/dev/null | head -1)"
    [[ "${1:-}" == update ]] || ask_yes "  Обновить до последней версии? [y/N]: " n || return 0
  fi
  asset=$(_xray_asset)
  [[ -n "$asset" ]] || { err "Архитектура $(uname -m) не поддерживается Xray"; return 1; }
  need_cmds unzip:unzip || return 1
  mktmp tmp -d || return 1
  base="https://github.com/XTLS/Xray-core/releases/latest/download"
  info "Скачиваю Xray ($asset)..."
  gh_fetch "$base/$asset.zip" "$tmp/x.zip" 1000000 zip || { err "Xray не скачался ни напрямую, ни через зеркала"; return 1; }
  chk="$GH_CHECK"
  gh_check_note Xray
  # .dgst рядом с архивом: строка «SHA2-256= <хеш>». С зеркала он ловит только
  # битую загрузку: подменивший архив подменил бы и его
  if [[ "$chk" == sum ]]; then ok "Контрольная сумма совпала"
  elif gh_fetch "$base/$asset.zip.dgst" "$tmp/dgst" 16 any; then
    want=$(grep -iE 'sha2?-?256' "$tmp/dgst" | grep -oE '[0-9a-fA-F]{64}' | head -1)
    rc=0; sha256_check "$tmp/x.zip" "$want" || rc=$?
    (( rc == 1 )) && { err "Контрольная сумма Xray не совпала"; return 1; }
    (( rc == 0 )) && [[ "$chk" != none ]] && ok "Контрольная сумма совпала"
  else
    warn "Файла с контрольной суммой нет — ставлю без проверки"
  fi
  unzip -qo "$tmp/x.zip" xray -d "$tmp" || { err "Архив не распаковался"; return 1; }
  unzip -qo "$tmp/x.zip" geoip.dat geosite.dat -d "$XRAY_ASSET_DIR" 2>/dev/null || true
  "$tmp/xray" version &>/dev/null || { err "Скачанный xray не запускается"; return 1; }
  [[ -x "$XRAY_BIN" ]] && cp -p "$XRAY_BIN" "$tmp/xray.prev" && prev="$tmp/xray.prev"
  install -m 755 "$tmp/xray" "$XRAY_BIN"
  ok "Xray: $("$XRAY_BIN" version 2>/dev/null | head -1)"
  _XRAY_TUN=""
  mkdir -p "$XRAY_DIR" && chmod 700 "$XRAY_DIR"
  [[ -f "$XRAY_CONF" ]] || py xray-default "$XRAY_CONF"
  # Новые версии Xray строже к конфигу — то, что писали прежние версии Тулзы,
  # приводится к ним заранее
  py xray-compat "$XRAY_CONF"
  if xray_is_up; then
    # Конфиг, который новый Xray не примет, уронил бы работающий туннель:
    # проверяем до перезапуска и в этом случае возвращаем прежний бинарь
    if [[ -n "$prev" ]] && ! why=$(xray_test); then
      err "Новый Xray не принимает конфиг:"
      sed 's/^/      /' <<< "$why"
      install -m 755 "$prev" "$XRAY_BIN"
      _XRAY_TUN=""
      warn "Вернул прежний Xray: $("$XRAY_BIN" version 2>/dev/null | head -1) — туннель работает на нём"
      return 1
    fi
    info "Перезапускаю туннель на новой версии"
    xray_restart
  fi
}

# ── Выходы (outbounds) ────────────────────────────────────
xray_add_outbound() {
  local link
  xray_installed || { err "Сначала установи Xray"; return 1; }
  read_line link "${C}  Ссылка (vless:// vmess:// trojan:// ss:// hysteria2://): ${N}"
  link="${link//[[:space:]]/}"
  [[ -n "$link" ]] || return 0
  xray_add_link "$link"
}

xray_add_link() {  # ссылка
  local link="$1" ob msgs tag probe why rc=0
  xray_installed || { err "Сначала установи Xray"; return 1; }
  mktmp msgs || return 1
  ob=$(py xray-link - <<< "$link" 2>"$msgs") || { err "Ссылка не разобрана: $(tail -1 "$msgs")"; return 1; }
  grep -q '^NOTE:' "$msgs" && sed -n 's/^NOTE:/  /p' "$msgs"
  grep -q '^UNSUPPORTED:' "$msgs" && { err "Транспорт $(sed -n 's/^UNSUPPORTED://p' "$msgs") не поддерживается"; return 1; }
  tag=$(python3 -I -c 'import json,sys; print(json.load(sys.stdin)["tag"])' <<< "$ob")
  # Проверяем outbound на самом бинаре до записи: неподдерживаемый протокол
  # (hysteria2 в апстримном Xray) иначе ломает весь конфиг.
  mktmp probe .json || return 1
  py xray-probe "$probe" <<< "$ob"
  if ! why=$(xray_test "$probe"); then
    err "Этот Xray не принимает такой выход:"
    sed 's/^/      /' <<< "$why"
    [[ "$link" =~ ^(hysteria2|hy2):// ]] && info "Hysteria2 есть в Xray 26 и новее — обнови Xray: Установить / обновить"
    return 1
  fi
  py xray-add "$XRAY_CONF" <<< "$ob" 2>/dev/null || rc=$?
  (( rc == 3 )) && { err "Выход $tag уже есть"; return 1; }
  (( rc == 0 )) || { err "Не удалось записать конфиг"; return 1; }
  if [[ "$(py xray-balancer-get "$XRAY_CONF" 2>/dev/null || echo off)" != off ]]; then ok "Выход $tag добавлен в балансировщик"
  else ok "Выход $tag добавлен и выбран активным"; fi
  if xray_is_up; then info "Туннель работает на прежнем выходе — перезапусти его"; fi
}

_xray_pick_tag() {  # → CHOSEN
  local tags=() i c
  mapfile -t tags < <(xray_tags)
  (( ${#tags[@]} )) || { warn "Выходов нет — добавь выход ссылкой"; return 1; }
  for i in "${!tags[@]}"; do echo -e "  ${C}$((i + 1)))${N} ${tags[$i]}"; done
  read_choice c "${C}  Выбор (0 — отмена): ${N}" 0 "${#tags[@]}" 0
  (( c )) || return 1
  CHOSEN="${tags[$((c - 1))]}"
}

xray_del_outbound() {
  xray_installed || { err "Xray не установлен"; return 1; }
  _xray_pick_tag || return 0
  xray_del_tag "$CHOSEN"
}

# Клиенты удалённых выходов (и клиенты обфускатора) — на выход по умолчанию;
# печатает, сколько их.
_xray_peers_untag() {  # тег...
  local f n=0 c
  for f in "$XRAY_PEERS" "$XRAY_PEERS.wgobf"; do
    [[ -f "$f" ]] || continue
    c=$(awk -F'|' 'NR == FNR {d[$0] = 1; next} NF > 1 && ($2 in d) {c++} END {print c + 0}' <(printf '%s\n' "$@") "$f")
    n=$((n + c))
    awk -F'|' 'NR == FNR {d[$0] = 1; next} NF > 1 && ($2 in d) {print $1; next} {print}' \
      <(printf '%s\n' "$@") "$f" > "$f.tmp" && mv -f "$f.tmp" "$f"
  done
  echo "$n"
}

xray_del_tag() {  # тег
  local n
  xray_tags | grep -qxF "$1" || { err "Выхода $1 нет"; return 1; }
  py xray-del "$XRAY_CONF" "$1"
  n=$(_xray_peers_untag "$1")
  _xray_prepare
  ok "Выход $1 удалён"
  [[ -n "$(_xsub_tag_id "$1")" ]] && info "Это сервер подписки — при её обновлении он вернётся (насовсем — «Серверы» подписки)"
  (( ${n:-0} )) && info "Его клиенты ($n) — теперь на выходе по умолчанию"
  if _xray_enabled; then _xray_apply_restart || return 1; fi
  return 0
}

# Режим входа Xray: native — свой inbound tun, tun2socks — через SOCKS.
xray_mode() { if xray_tun_supported; then echo native; else echo tun2socks; fi; }

_xray_prepare() { py xray-prepare "$XRAY_CONF" "$(xray_mode)" "$XRAY_PEERS"; }

# Настройку поменяли — туннель перезапускается с ней. Не поднялся — она всё
# равно сохранена, но это не «готово»: бот, панель и CLI покажут ошибку
_xray_apply_restart() {
  info "Перезапускаю туннель"
  xray_restart && return 0
  err "Изменение сохранено, но туннель Xray с ним не поднялся"
  return 1
}

# Выход по умолчанию — для клиентов без своего выхода. Балансировщик выключается.
xray_main_set() {  # тег
  xray_installed || { err "Xray не установлен"; return 1; }
  xray_tags | grep -qxF "$1" || { err "Выхода $1 нет"; return 1; }
  py xray-main "$XRAY_CONF" "$1" || return 1
  ok "Выход по умолчанию: $1"
  if _xray_enabled; then _xray_apply_restart || return 1; fi
  return 0
}

# Выход клиента: тег или default (выход по умолчанию / балансировщик).
# Клиент заодно включается в Xray.
xray_client_out() {  # имя тег|default
  local name="$1" tag="$2" ip old new
  xray_installed || { err "Xray не установлен"; return 1; }
  ip=$(clients_name_ip | awk -F'|' -v n="$name" '$1 == (n "") {print $2; exit}')
  [[ -n "$ip" ]] || { err "Клиента $name нет"; return 1; }
  if [[ "$tag" != default ]]; then
    xray_tags | grep -qxF "$tag" || { err "Выхода $tag нет"; return 1; }
    if ! xray_tun_supported; then
      err "Свой выход клиенту — только с inbound tun в самом Xray, а эта сборка его не умеет"
      info "Обнови Xray: Туннели → Xray → Установить / обновить"
      return 1
    fi
  fi
  peers_sync "$XRAY_PEERS"; peers_seed "$XRAY_PEERS"
  old=$(grep -E "^${ip//./\\.}(\||$)" "$XRAY_PEERS" | head -1)
  new="$ip"; [[ "$tag" == default ]] || new="$ip|$tag"
  peers_add "$XRAY_PEERS" "$ip" "$new"
  ok "$name → $([[ "$tag" == default ]] && echo "выход по умолчанию" || echo "$tag")"
  xray_is_up || return 0
  # Правила по адресу в конфиге Xray меняются, только если выход клиента был
  # или стал своим; иначе хватает маршрута клиента в xray0
  if [[ "$old" != "$new" && ( "$old" == *"|"* || "$new" == *"|"* ) ]]; then
    _xray_prepare
    _xray_apply_restart || return 1
  else
    _tunnel_rules_refresh "$XRAY_PEERS" "$XRAY_IF" "$XRAY_TABLE"
  fi
  return 0
}

# «имя|ip|выход» клиентов Xray со своим выходом.
xray_client_outs() {
  local name ip line
  [[ -f "$XRAY_PEERS" ]] || return 0
  while IFS='|' read -r name ip; do
    line=$(grep -E "^${ip//./\\.}\|" "$XRAY_PEERS" | head -1)
    [[ -n "$line" ]] && echo "$name|$ip|${line#*|}"
  done < <(clients_name_ip)
  return 0
}

xray_main_menu() {
  local tags=() i c
  mapfile -t tags < <(xray_tags)
  (( ${#tags[@]} )) || { warn "Выходов нет — добавь выход ссылкой"; return 0; }
  echo -e "  Сейчас: ${W}$(py xray-main-get "$XRAY_CONF" | sed 's/^balancer$/балансировщик/')${N}"
  _xray_pick_tag || return 0
  xray_main_set "$CHOSEN"
}

xray_client_menu() {
  local tags=() i c name cur
  xray_installed || { err "Xray не установлен"; return 1; }
  mapfile -t tags < <(xray_tags)
  (( ${#tags[@]} >= 2 )) || { warn "Свой выход клиенту — когда выходов хотя бы два"; return 0; }
  _pick_client || return 0
  name="${CHOSEN%%$'\t'*}"
  [[ -n "$name" ]] || { warn "У клиента нет имени"; return 0; }
  cur=$(xray_client_outs | awk -F'|' -v n="$name" '$1 == (n "") {print $3}')
  echo -e "  Сейчас: ${W}${cur:-выход по умолчанию}${N}"
  echo -e "  ${C}0)${N} Выход по умолчанию ${D}($(py xray-main-get "$XRAY_CONF" | sed 's/^balancer$/балансировщик/'))${N}"
  for i in "${!tags[@]}"; do echo -e "  ${C}$((i + 1)))${N} ${tags[$i]}"; done
  read_choice c "${C}  Выход [0-${#tags[@]}]: ${N}" 0 "${#tags[@]}" 0
  if (( c == 0 )); then xray_client_out "$name" default; else xray_client_out "$name" "${tags[$((c - 1))]}"; fi
}

xray_balancer() {  # стратегия
  py xray-balancer "$XRAY_CONF" "$1" || return 1
  if [[ "$1" == off ]]; then ok "Балансировщик выключен"; else ok "Балансировщик: $1"; fi
  if _xray_enabled; then _xray_apply_restart || return 1; fi
  return 0
}

# Observatory (leastPing|leastLoad): URL / интервал / параллельная проверка выходов.
xray_obs_on() {
  local b
  if [[ -n "${API_RO:-}" ]]; then _xray_facts; b=$_XF_BAL
  else b=$(py xray-balancer-get "$XRAY_CONF" 2>/dev/null) || return 1; fi
  [[ "$b" == leastPing || "$b" == leastLoad ]]
}

xray_observatory() {  # url|interval|concurrency значение
  local field="${1:-}" value="${2:-}"
  [[ "$field" =~ ^(url|interval|concurrency)$ && -n "$value" ]] \
    || { err "observatory: url URL | interval 10s|15s|30s|1m|2m | concurrency on|off"; return 1; }
  xray_installed || { err "Xray не установлен"; return 1; }
  py xray-observatory-set "$XRAY_CONF" "$field" "$value" >/dev/null || return 1
  case "$field" in
    url) ok "URL проверки: $value" ;;
    interval) ok "Интервал проверки: $value" ;;
    concurrency) ok "Параллельная проверка: $value" ;;
  esac
  if _xray_enabled; then _xray_apply_restart || return 1; fi
  return 0
}

xray_observatory_menu() {
  local c url interval conc=0 urls ivals line
  xray_obs_on || { warn "Проверка выходов — только при leastPing или leastLoad"; return 0; }
  line=$(py xray-observatory-get "$XRAY_CONF" shell 2>/dev/null) || return 1
  IFS=$'\t' read -r url interval conc <<< "$line"
  echo -e "  URL проверки: ${W}${url:-?}${N}"
  echo -e "  Интервал    : ${W}${interval:-?}${N}"
  echo -e "  Параллельно : ${W}$( (( conc )) && echo вкл || echo выкл)${N}"
  echo -e "  ${C}1)${N} URL проверки ${D}— Google / Gstatic / Cloudflare / свой${N}"
  echo -e "  ${C}2)${N} Интервал ${D}— 10s / 15s / 30s / 1m / 2m${N}"
  echo -e "  ${C}3)${N} Параллельная проверка выходов ${D}— переключить${N}"
  read_choice c "${C}  Выбор [1-3] (0 — назад): ${N}" 0 3 0
  case "$c" in
    1)
      urls=("https://www.google.com/generate_204" "https://www.gstatic.com/generate_204"
            "http://cp.cloudflare.com/generate_204")
      echo -e "  ${C}1)${N} Google ${D}— ${urls[0]}${N}"
      echo -e "  ${C}2)${N} Gstatic ${D}— ${urls[1]}${N}"
      echo -e "  ${C}3)${N} Cloudflare ${D}— ${urls[2]}${N}"
      echo -e "  ${C}4)${N} Свой URL"
      read_choice c "${C}  URL [1-4] (0 — отмена): ${N}" 0 4 0
      (( c )) || return 0
      if (( c == 4 )); then
        read_line url "${C}  http(s)://… : ${N}"
        [[ -n "$url" ]] || return 0
      else
        url="${urls[$((c - 1))]}"
      fi
      xray_observatory url "$url" || true ;;
    2)
      ivals=(10s 15s 30s 1m 2m)
      echo -e "  ${C}1)${N} 10s  ${C}2)${N} 15s  ${C}3)${N} 30s  ${C}4)${N} 1m  ${C}5)${N} 2m"
      read_choice c "${C}  Интервал [1-5] (0 — отмена): ${N}" 0 5 0
      (( c )) || return 0
      xray_observatory interval "${ivals[$((c - 1))]}" || true ;;
    3)
      if (( conc )); then xray_observatory concurrency off || true
      else xray_observatory concurrency on || true; fi ;;
  esac
}

xray_balancer_menu() {
  local c s=(random roundRobin leastPing leastLoad off) n bal max=5
  n=$(xray_tags | grep -c . || true)
  (( n >= 2 )) || { warn "Для балансировки нужно минимум 2 выхода"; return 0; }
  bal=$(py xray-balancer-get "$XRAY_CONF")
  echo -e "  Сейчас: ${W}$bal${N}"
  echo -e "  ${C}1)${N} random ${D}— случайный выход${N}"
  echo -e "  ${C}2)${N} roundRobin ${D}— по очереди${N}"
  echo -e "  ${C}3)${N} leastPing ${D}— самый быстрый${N}"
  echo -e "  ${C}4)${N} leastLoad ${D}— наименее загружен${N}"
  echo -e "  ${C}5)${N} Выключить ${D}— первый выход${N}"
  if [[ "$bal" == leastPing || "$bal" == leastLoad ]]; then
    echo -e "  ${C}6)${N} Проверка выходов ${D}— URL / интервал / параллельно${N}"
    max=6
  fi
  read_choice c "${C}  Выбор [1-$max] (0 — отмена): ${N}" 0 "$max" 0
  (( c )) || return 0
  if (( c == 6 )); then xray_observatory_menu; return; fi
  xray_balancer "${s[$((c - 1))]}"
}

# ── РФ-сайты напрямую ─────────────────────────────────────
# Базы runetfreedom лежат рядом с xray: ext:geoip_RU.dat / ext:geosite_RU.dat.
xray_ru_update() {
  local tmp f want rc bak="" why
  mktmp tmp -d || return 1
  for f in geoip geosite; do
    gh_fetch "$XRAY_RUGEO_URL/$f.dat" "$tmp/$f.dat" 100000 any || { err "Не скачался $f.dat"; return 1; }
    want=""
    gh_check_note "$f.dat"
    [[ "$GH_CHECK" == sum ]] && continue
    gh_fetch "$XRAY_RUGEO_URL/$f.dat.sha256sum" "$tmp/$f.sha" 64 any && want=$(awk '{print $1; exit}' "$tmp/$f.sha")
    rc=0; sha256_check "$tmp/$f.dat" "$want" || rc=$?
    (( rc == 1 )) && { err "$f.dat: контрольная сумма не совпала"; return 1; }
  done
  if [[ -f "$XRAY_ASSET_DIR/geoip_RU.dat" ]]; then
    bak="$tmp/bak"; mkdir -p "$bak"
    cp -a "$XRAY_ASSET_DIR"/geo{ip,site}_RU.dat "$bak/" 2>/dev/null || true
  fi
  install -m 644 "$tmp/geoip.dat" "$XRAY_ASSET_DIR/geoip_RU.dat"
  install -m 644 "$tmp/geosite.dat" "$XRAY_ASSET_DIR/geosite_RU.dat"
  if xray_ru_on && ! why=$(xray_test); then
    err "Xray не принял новые базы: $why"
    [[ -n "$bak" ]] && cp -a "$bak"/* "$XRAY_ASSET_DIR/" && warn "Возвращены прежние базы"
    return 1
  fi
  ok "РФ-базы обновлены"
}

_xray_ru_timer() {
  if [[ "$1" == off ]]; then remove_unit awg-xray-rugeo.timer awg-xray-rugeo.service; return 0; fi
  write_unit awg-xray-rugeo.service <<EOF
[Unit]
Description=AWG Toolza — обновление РФ-баз Xray
After=network-online.target

[Service]
Type=oneshot
ExecStart=$SCRIPT_PATH --xray-ru-update
EOF
  write_unit awg-xray-rugeo.timer <<'EOF'
[Unit]
Description=AWG Toolza — обновление РФ-баз Xray раз в неделю

[Timer]
OnCalendar=weekly
RandomizedDelaySec=6h
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl enable --now awg-xray-rugeo.timer &>/dev/null || warn "Таймер обновления баз не включился"
}

xray_ru_toggle() {
  xray_installed || { err "Xray не установлен"; return 1; }
  if xray_ru_on; then xray_ru_set off
  else
    echo -e "  ${D}.ru/.su/.рф, сервисы «только из РФ» и РФ-IP пойдут с сервера напрямую —${N}"
    echo -e "  ${D}нужно, когда сервер в РФ, а Xray ведёт за границу.${N}"
    xray_ru_set on
  fi
}

# РФ-сайты напрямую: on|off. Работающий туннель перезапускается.
xray_ru_set() {
  local bak why
  xray_installed || { err "Xray не установлен"; return 1; }
  if [[ "$1" == off ]]; then
    xray_ru_on && { py xray-ru "$XRAY_CONF" off && _xray_ru_timer off; }
    ok "РФ-сайты идут через туннель"
  else
    [[ -f "$XRAY_ASSET_DIR/geoip_RU.dat" && -f "$XRAY_ASSET_DIR/geosite_RU.dat" ]] || xray_ru_update || return 1
    mktmp bak || return 1
    cp -a "$XRAY_CONF" "$bak"
    py xray-ru "$XRAY_CONF" on || return 1
    if ! why=$(xray_test); then
      cp -a "$bak" "$XRAY_CONF"
      err "Xray отверг правила — конфиг возвращён: $why"
      return 1
    fi
    _xray_ru_timer on
    ok "РФ-сайты идут напрямую, базы обновляются раз в неделю"
  fi
  if _xray_enabled; then _xray_apply_restart || return 1; fi
  return 0
}

# ── Подписка ──────────────────────────────────────────────
# Адрес подписки — секрет (в нём ключ доступа к серверам провайдера): лежит в
# sub.conf (600), в аргументы команд и журналы не попадает — curl получает
# его конфигом через stdin, на экранах только сайт. Серверы подписки — выходы
# с тегами sub_…: обновление заменяет только их, свои выходы (ссылкой) не
# трогает. Каждый сервер проверяется на самом Xray; конфиг, который Xray не
# принял, и подписка, через новые серверы которой не пошёл трафик, —
# откатываются к прежним выходам. Таймер раз в час смотрит срок и идёт через
# замок API — не мешает правкам из бота и панели.
#
# Приложение: провайдер смотрит на заголовки запроса (User-Agent, X-HWID…) и
# серверы отдаёт только «своим» приложениям, остальным — заглушки или ошибку.
# Варианты: v2rayn — как раньше (без HWID); happ — приложение для iOS, incy и
# v2raytun — для Android: всегда с HWID, как настоящие (провайдер с лимитом
# устройств засчитает одно);
# custom — свои заголовки. auto перебирает их, пока не придут серверы. Удачные
# заголовки — в sub.conf (HEADERS): плановое обновление идёт ими же, без
# перебора, — HWID и «устройство» не меняются.
XSUB_WHY="" XSUB_URL="" XSUB_HWID="" XSUB_STAMP=""

# Несколько подписок: №1 — sub.conf, sub.list, sub.all, теги sub_…; №2…9 — sub2.conf,
# sub2.list, sub2.all, теги sub2_… (у каждой — свой адрес, приложение и HWID,
# название, исключения). Функции ниже работают с текущей (_xsub_use N): её
# файлы — в XRAY_SUB_CONF и XRAY_SUB_LIST, номер — в XSUB_ID.
XSUB_ID=1
_xsub_use() {  # номер 1…9
  local n="${1:-1}" sfx=""
  [[ "$n" =~ ^[1-9]$ ]] || n=1
  [[ "$n" == 1 ]] || sfx=$n
  XSUB_ID=$n XRAY_SUB_CONF="$XRAY_DIR/sub$sfx.conf" XRAY_SUB_LIST="$XRAY_DIR/sub$sfx.list"
}
_xsub_pfx() { if [[ "$XSUB_ID" == 1 ]]; then echo sub_; else echo "sub${XSUB_ID}_"; fi; }
_xsub_all() { echo "${XRAY_SUB_LIST%.list}.all"; }
# Номера заданных подписок (с адресом)
xray_sub_ids() {
  local n sfx
  for n in 1 2 3 4 5 6 7 8 9; do
    sfx=""; [[ "$n" == 1 ]] || sfx=$n
    grep -q '^URL=.' "$XRAY_DIR/sub$sfx.conf" 2>/dev/null && echo "$n"
  done
  return 0
}
xray_sub_any() { [[ -n "$(xray_sub_ids)" ]]; }
# Номер для новой подписки — первый свободный (у него могло остаться «устройство» прежней)
xray_sub_next() {
  local n sfx
  for n in 1 2 3 4 5 6 7 8 9; do
    sfx=""; [[ "$n" == 1 ]] || sfx=$n
    grep -q '^URL=.' "$XRAY_DIR/sub$sfx.conf" 2>/dev/null || { echo "$n"; return 0; }
  done
  return 1
}
# Списки имён серверов всех подписок — через «:» (имена выходов)
_xsub_lists() {
  local f out=()
  # Текущий список — первым (его путь могут переопределить), без повторов
  for f in "$XRAY_SUB_LIST" "$XRAY_DIR"/sub.list "$XRAY_DIR"/sub[2-9].list; do
    [[ -f "$f" && " ${out[*]} " != *" $f "* ]] && out+=("$f")
  done
  (IFS=:; echo "${out[*]}")
}
# Номер подписки по тегу выхода; не сервер подписки — пусто
_xsub_tag_id() { [[ "$1" =~ ^sub([2-9]?)_ ]] && echo "${BASH_REMATCH[1]:-1}"; }

_xsub_get() { sed -n "s/^$1=//p" "$XRAY_SUB_CONF" 2>/dev/null | tail -1; }
# Число из sub.conf (файл мог прийти из чужого бэкапа — в арифметику только цифры)
_xsub_num() { local v; v=$(_xsub_get "$1"); [[ "$v" =~ ^[0-9]{1,20}$ ]] && echo "$v" || echo 0; }

_xsub_set() {  # КЛЮЧ=ЗНАЧЕНИЕ...
  local kv keys=()
  mkdir -p "$XRAY_DIR"
  for kv in "$@"; do keys+=("${kv%%=*}"); done
  { grep -vE "^($(IFS='|'; echo "${keys[*]}"))=" "$XRAY_SUB_CONF" 2>/dev/null
    for kv in "$@"; do printf '%s\n' "${kv//[$'\n\r']/ }"; done; } | write_file "$XRAY_SUB_CONF" 600
}

_xsub_fail() { XSUB_WHY="$1"; err "$1"; return 1; }

xray_sub_on() { [[ -n "$(_xsub_get URL)" ]]; }

# Название подписки для экранов: своё, иначе из самой подписки (profile-title), иначе сайт
xray_sub_name() {
  local n; n=$(_xsub_get NAME)
  [[ -n "$n" ]] || n=$(_xsub_get TITLE)
  [[ -n "$n" ]] || n=$(xray_sub_site)
  printf '%s\n' "$n"
}

# Своё название подписки; пустое — как в подписке. Не длиннее 32 знаков.
_xsub_name_ok() {  # название → печатает очищенное (без управляющих символов, «\» и «|»)
  local n="${1//[[:cntrl:]\\|]/ }"
  n="${n#"${n%%[![:space:]]*}"}"; n="${n%"${n##*[![:space:]]}"}"
  (( ${#n} <= 32 )) || { err "Название подписки — не длиннее 32 знаков"; return 1; }
  printf '%s\n' "$n"
}
xray_sub_name_set() {  # [название]
  local n
  xray_sub_on || { err "Подписка не задана"; return 1; }
  n=$(_xsub_name_ok "${1:-}") || { echo "$n"; return 1; }
  _xsub_set "NAME=$n"
  ok "Название подписки: $(xray_sub_name)"
}

# Сайт подписки для показа — адрес целиком секрет
xray_sub_site() {  # [адрес]
  local a="${1:-$(_xsub_get URL)}"
  a="${a#*://}"; a="${a%%[/?#]*}"; echo "${a##*@}"
}

# Адрес: https (http — только с подтверждением insecure: его могут подменить
# по дороге), без пробелов, кавычек и обратной косой — он уходит в конфиг curl
_xsub_url_ok() {  # адрес 0|1
  local u="$1" site
  if (( ${#u} > 2048 )) || [[ -z "$u" || "$u" == *[[:space:]]* || "$u" == *[[:cntrl:]]* || "$u" == *'"'* || "$u" == *'\'* ]]; then
    _xsub_fail "Адрес подписки: без пробелов и кавычек, не длиннее 2048 знаков"; return 1
  fi
  case "$u" in
    https://*) ;;
    http://*) [[ "$2" == 1 ]] || { _xsub_fail "Подписка по http: её могут подменить по дороге — нужен https или подтверждение"; return 3; } ;;
    *) _xsub_fail "Адрес подписки начинается с https://"; return 1 ;;
  esac
  site=$(xray_sub_site "$u")
  [[ -n "${site%%:*}" && "$site" != :* ]] || { _xsub_fail "В адресе подписки нет сайта"; return 1; }
}

# Ссылка приложения вместо адреса (happ://add/https://…, sub://https://…,
# sub://<base64 адреса>) — вынуть из неё адрес подписки в XSUB_URL.
# happ://crypt… — адрес, зашифрованный для одного Happ: не расшифровываем.
_xsub_url_norm() {  # адрес
  local u="$1" rest low pre dec
  XSUB_URL="$u"
  case "${u,,}" in
    happ://crypt*)
      _xsub_fail "Это зашифрованная ссылка Happ (happ://crypt…) — Тулза её не расшифровывает: возьми у провайдера обычный адрес подписки https://…"
      return 1 ;;
    https://*|http://*) return 0 ;;
    [a-z]*://*) ;;
    *) return 0 ;;
  esac
  rest="${u#*://}"
  # Адрес внутри закодирован: https%3A%2F%2F…
  [[ "${rest,,}" == *%3a%2f%2f* ]] && rest=$(printf '%b' "${rest//%/\\x}")
  low="${rest,,}"
  if [[ "$low" == *https://* ]]; then pre="${low%%https://*}"
  elif [[ "$low" == *http://* ]]; then pre="${low%%http://*}"
  else
    dec="${rest%%[#?]*}"; dec="${dec//-/+}"; dec="${dec//_//}"
    while (( ${#dec} % 4 )); do dec+="="; done
    dec=$(base64 -d 2>/dev/null <<< "$dec" | tr -d '\000-\037')
    if [[ "${dec,,}" == http://* || "${dec,,}" == https://* ]]; then XSUB_URL="$dec"; return 0; fi
    _xsub_fail "Это ссылка приложения (${u%%://*}://…), а не адрес подписки: нужен адрес https://…"
    return 1
  fi
  XSUB_URL="${rest:${#pre}}"
}

_xsub_label() {  # вариант
  case "$1" in
    auto) echo "Авто" ;;
    happ|happ-hwid) echo "Happ iOS" ;;
    incy|incy-hwid) echo "INCY Android" ;;
    v2raytun) echo "v2RayTun Android" ;;
    custom) echo "свои заголовки" ;;
    *) echo "v2rayN" ;;
  esac
}

# Варианты по порядку: авто — сперва v2rayN (без HWID: устройство у провайдера
# не занимается), потом приложения с HWID
_xsub_tries() {  # приложение
  case "$1" in
    v2rayn|custom|happ|incy|v2raytun) echo "$1" ;;
    *) echo "v2rayn happ incy v2raytun" ;;
  esac
}

# Выбранное приложение (по умолчанию — подобрать)
_xsub_app() {
  local a; a=$(_xsub_get APP)
  case "$a" in v2rayn|happ|incy|v2raytun|custom) echo "$a" ;; *) echo auto ;; esac
}

# С какими заголовками подписка скачалась в последний раз (старые установки — v2rayN)
_xsub_got() {
  local g; g=$(_xsub_get APPGOT); g="${g%-hwid}"
  case "$g" in
    v2rayn|happ|incy|v2raytun|custom) echo "$g" ;;
    *) if xray_sub_on; then echo v2rayn; fi ;;
  esac
}

xray_sub_app_label() {
  local a g; a=$(_xsub_app); g=$(_xsub_got)
  if [[ -z "$g" ]]; then _xsub_label "$a"
  elif [[ "$a" == auto ]]; then echo "Авто → $(_xsub_label "$g")"
  else _xsub_label "$g"; fi
}

# HWID у каждого приложения свой и в его виде, как у настоящего: Happ — 16 hex,
# v2RayTun — 16 HEX (Android ID), INCY — UUID заглавными. Создаётся один раз и
# хранится (HWID_happ, HWID_incy, HWID_v2raytun) и переживает удаление
# подписки: провайдер с лимитом устройств видит одно устройство на
# приложение, сколько бы раз подписка ни скачивалась, и «устройство» не
# меняет систему с iOS на Android.
_xsub_hwid_ok() { [[ "$1" =~ ^[A-Za-z0-9_-]{4,64}$ ]]; }
_xsub_hwid_gen() {  # приложение
  local x; x=$(od -An -tx1 -N16 /dev/urandom | tr -d ' \n')
  case "$1" in
    incy) x="${x^^}"; echo "${x:0:8}-${x:8:4}-${x:12:4}-${x:16:4}-${x:20:12}" ;;
    v2raytun) x="${x^^}"; echo "${x:0:16}" ;;
    *) echo "${x:0:16}" ;;
  esac
}
# HWID приложения без создания: его собственный или (у Happ) прежний общий из
# первых сборок — им провайдер это устройство уже знает
_xsub_hwid_of() {  # приложение
  local h; h=$(_xsub_get "HWID_$1")
  [[ "$1" == happ ]] && ! _xsub_hwid_ok "$h" && [[ "$(_xsub_get HWOWN)" != 1 ]] && h=$(_xsub_get HWID)
  _xsub_hwid_ok "$h" && echo "$h"
  return 0
}
_xsub_device() {  # приложение (happ|incy|v2raytun) → XSUB_HWID, XSUB_STAMP
  local app="${1:-happ}" upd=()
  XSUB_HWID=$(_xsub_hwid_of "$app"); XSUB_STAMP=$(_xsub_get STAMP)
  if ! _xsub_hwid_ok "$XSUB_HWID"; then XSUB_HWID=$(_xsub_hwid_gen "$app"); upd+=("HWID_$app=$XSUB_HWID"); fi
  [[ "$XSUB_STAMP" =~ ^[0-9]{9,11}$ ]] || { XSUB_STAMP=$(date +%s); upd+=("STAMP=$XSUB_STAMP"); }
  _xsub_hwid_ok "$XSUB_HWID" || return 1
  (( ${#upd[@]} )) && _xsub_set "${upd[@]}"
  return 0
}

# HWID для показа (начало и конец) — того приложения, которым подписка скачана
_xsub_hwid_show() {
  local h="" g; g=$(_xsub_got)
  [[ "$g" =~ ^(happ|incy|v2raytun)$ ]] && h=$(_xsub_hwid_of "$g")
  _xsub_hwid_ok "$h" || return 0
  if (( ${#h} > 8 )); then echo "${h:0:4}…${h: -2}"; else echo "${h:0:2}…"; fi
}

# Заголовки варианта — строки «Имя: значение». saved — с которыми подписка
# скачалась в последний раз; custom — свои (файлом или из sub.conf).
_xsub_hdrs() {  # вариант [файл своих заголовков]
  local v="$1" b model ios a
  local models=("iPhone 15 Pro" "iPhone 15 Pro Max" "iPhone 16" "iPhone 16 Pro" "iPhone 16 Pro Max")
  local droids=("samsung SM-S911B" "samsung SM-S918B" "samsung SM-S921B" "samsung SM-S938B" "samsung SM-A556B" "Google Pixel 8")
  case "$v" in
    v2rayn) echo "User-Agent: $XRAY_SUB_UA"; return 0 ;;
    custom) if [[ -n "${2:-}" ]]; then cat "$2"; return; fi
            b=$(_xsub_get CUSTOM); [[ -n "$b" ]] && base64 -d <<< "$b" 2>/dev/null
            return 0 ;;
    saved)  b=$(_xsub_get HEADERS)
            if [[ -n "$b" ]]; then base64 -d <<< "$b" 2>/dev/null; else echo "User-Agent: $XRAY_SUB_UA"; fi
            return 0 ;;
  esac
  v="${v%-hwid}"
  _xsub_device "$v" || return 1
  # Модель и версия iOS — от HWID, всегда одни и те же для него
  if [[ "${XSUB_HWID:0:3}" =~ ^[0-9a-fA-F]{3}$ ]]; then a=$((16#${XSUB_HWID:0:2})); b=$((16#${XSUB_HWID:2:1}))
  else a=$(printf '%s' "$XSUB_HWID" | cksum); a=${a%% *}; b=$((a / 7)); fi
  model="${models[$(( a % ${#models[@]} ))]}"
  ios="18.$(( b % 6 + 1 ))"
  case "$v" in
    happ)
      echo "User-Agent: Happ/$XRAY_SUB_HAPP/ios/$XSUB_STAMP"
      echo "X-Device-OS: iOS"
      echo "X-HWID: $XSUB_HWID"
      printf '%s\n' "X-Device-Locale: ru" "X-Ver-OS: $ios" "X-App-Version: $XRAY_SUB_HAPP" "X-Device-Model: $model" ;;
    incy)
      # Так его видит провайдер: «Android / 17»; HWID — UUID заглавными
      echo "User-Agent: INCY/$XRAY_SUB_INCY/android Dalvik/2.1.0"
      echo "X-HWID: $XSUB_HWID"
      printf '%s\n' "X-Device-OS: Android" "X-Ver-OS: $XRAY_SUB_ANDROID" \
        "X-Device-Model: ${droids[$(( (a + 1) % ${#droids[@]} ))]}" ;;
    v2raytun)
      # Так его видит провайдер: «Android / Android 17», модель телефона; HWID —
      # 16 HEX, как Android ID
      echo "User-Agent: v2raytun/android"
      echo "X-HWID: $XSUB_HWID"
      printf '%s\n' "X-Device-OS: Android" "X-Ver-OS: Android $XRAY_SUB_ANDROID" \
        "X-Device-Model: ${droids[$(( a % ${#droids[@]} ))]}" ;;
    *) return 1 ;;
  esac
}

# Проверить заголовки: «Имя: значение» по строке; пустые строки, «#…» и строки
# без значения (шаблон «все заголовки») — пропуск. Уходят в конфиг curl —
# без кавычек, обратной косой и управляющих символов. Заголовки самого
# соединения (Host, Content-Length…) — нельзя; Accept-Encoding curl ставит сам.
_xsub_hdr_clean() {  # файл-вход файл-выход
  local line name val show n=0
  : > "$2" || return 1
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    line="${line#"${line%%[![:space:]]*}"}"; line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    show="${line:0:40}"; show="${show//[[:cntrl:]\\]/?}"
    if [[ "$line" != *:* ]]; then XSUB_WHY="строка «$show»: нужен вид «Имя: значение»"; return 1; fi
    name="${line%%:*}"; val="${line#*:}"
    name="${name%"${name##*[![:space:]]}"}"; val="${val#"${val%%[![:space:]]*}"}"
    [[ -n "$val" ]] || continue
    if [[ ! "$name" =~ ^[A-Za-z0-9_-]{1,64}$ ]]; then
      XSUB_WHY="имя заголовка в строке «$show»: латиница, цифры, - и _"; return 1
    fi
    case "${name,,}" in
      accept-encoding) continue ;;
      host|content-length|connection|transfer-encoding|upgrade|te|trailer|keep-alive|expect|proxy-*)
        XSUB_WHY="заголовок $name задаёт само соединение — его нельзя"; return 1 ;;
    esac
    if (( ${#val} > 512 )) || [[ "$val" == *[[:cntrl:]]* || "$val" == *'"'* || "$val" == *'\'* ]]; then
      XSUB_WHY="значение $name: без кавычек и обратной косой, не длиннее 512 знаков"; return 1
    fi
    if (( ++n > 20 )); then XSUB_WHY="заголовков больше 20"; return 1; fi
    printf '%s: %s\n' "$name" "$val" >> "$2"
  done < <(head -n 200 "$1" 2>/dev/null)
  (( n )) || { XSUB_WHY="нет ни одного заголовка «Имя: значение»"; return 1; }
}

# Заголовки последнего удачного запроса для показа: от HWID — только начало
_xsub_hdr_show() {
  xray_sub_on || return 0
  _xsub_hdrs saved | head -n 20 | tr -d '\000-\011\013-\037\177' \
    | sed -E 's/^(X-HWID: *[0-9A-Za-z]{4})[0-9A-Za-z]*/\1…/I'
}

# Скачать подписку в каталог: body и headers. Заголовки запроса — файлом
# (проверенные «Имя: значение»): с адресом уходят в конфиг curl через stdin,
# в аргументах (их видно в ps) их нет. Ответ больше XRAY_SUB_MAX — отказ.
# 0 — скачано; 2 — сервер ответил ошибкой (другому приложению может ответить,
# причина — в XSUB_WHY); 1 — сеть, размер (XSUB_WHY — готовое сообщение).
_xsub_fetch() {  # адрес 0|1 каталог файл-заголовков
  local url="$1" dir="$3" proto='=https' rc size why
  [[ "$2" == 1 ]] && proto='=https,http'
  XSUB_WHY=""
  { local line ua="$XRAY_SUB_UA"
    printf 'url = "%s"\n' "$url"
    while IFS= read -r line; do
      if [[ "${line,,}" == user-agent:* ]]; then ua="${line#*: }"; else printf 'header = "%s"\n' "$line"; fi
    done < "$4"
    printf 'user-agent = "%s"\n' "$ua"; } \
    | curl -K - -sS -f -L --compressed --max-redirs 3 --proto "$proto" --proto-redir "$proto" --connect-timeout 15 \
        --max-time 60 -D "$dir/headers" -o - 2>"$dir/err" \
    | head -c $((XRAY_SUB_MAX + 1)) > "$dir/body"
  rc=${PIPESTATUS[1]}
  size=$(stat -c %s "$dir/body" 2>/dev/null || echo 0)
  (( size > XRAY_SUB_MAX )) && { XSUB_WHY="Подписка больше 2 МБ — это не список серверов"; return 1; }
  (( rc == 0 )) && return 0
  why=$(tail -1 "$dir/err" 2>/dev/null | sed 's/^curl: ([0-9]*) //')
  why="${why//"$url"/$(xray_sub_site "$url")}"
  case "$rc" in
    1) why="перенаправление на другой протокол — запрещено" ;;
    6) why="сайт подписки не найден (DNS)" ;;
    7) why="сайт подписки недоступен" ;;
    22) why="сервер подписки ответил ошибкой ${why##*error: }" ;;
    28) why="сервер подписки не ответил за 60 с" ;;
    47) why="слишком много перенаправлений" ;;
  esac
  XSUB_WHY="${why:-curl $rc}"
  (( rc == 22 )) && return 2
  XSUB_WHY="Подписка не скачалась: $XSUB_WHY"
  return 1
}

_xsub_count() { python3 -I -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["items"]))' "$1"; }

# Серверы подписки, которых этот Xray не принимает, — убрать (печатает их имена).
# Сначала все разом; не принят конфиг — по одному.
_xsub_probe() {  # parsed.json
  local probe n i bad=()
  probe=$(mktemp --suffix=.json /tmp/awg2.XXXXXX) || return 1
  if py xray-sub-probe "$1" "$probe" && xray_test "$probe" >/dev/null; then rm -f "$probe"; return 0; fi
  n=$(_xsub_count "$1") || { rm -f "$probe"; return 1; }
  for ((i = 0; i < n; i++)); do
    { py xray-sub-probe "$1" "$probe" "$i" && xray_test "$probe" >/dev/null; } || bad+=("$i")
  done
  rm -f "$probe"
  (( ${#bad[@]} )) && py xray-sub-drop "$1" "${bad[@]}"
  return 0
}

_xsub_rollback() {  # каталог копий
  local f
  cp -a "$1/config.json" "$XRAY_CONF"
  if [[ -f "$1/${XRAY_SUB_LIST##*/}" ]]; then cp -a "$1/${XRAY_SUB_LIST##*/}" "$XRAY_SUB_LIST"; else rm -f "$XRAY_SUB_LIST"; fi
  for f in "$XRAY_PEERS" "$XRAY_PEERS.wgobf"; do [[ -f "$1/${f##*/}" ]] && cp -a "$1/${f##*/}" "$f"; done
  return 0
}

# Туннель Xray включён (работает или должен работать)
_xray_enabled() { [[ -f "$XRAY_STATE" ]] || xray_is_up; }

# Скачать, разобрать, проверить и применить подписку; записать её сведения.
# Варианты заголовков — по порядку, до первого, с которым пришли серверы
# (сеть недоступна — дальше не пробуем). Работающий туннель перезапускается,
# только если серверы поменялись.
_xray_sub_sync() {  # адрес 0|1 варианты [файл своих заголовков]
  local d res changed gone=() n bad moved="" why="" meta=() f v rc=0 got="" tries=() app=() sum=""
  XSUB_WHY=""
  mktmp d -d || return 1
  read -r -a tries <<< "${3:-saved}"
  for v in "${tries[@]}"; do
    _xsub_hdrs "$v" "${4:-}" > "$d/h.in" || { _xsub_fail "Заголовки для $(_xsub_label "$v") не собраны"; return 1; }
    _xsub_hdr_clean "$d/h.in" "$d/h.$v" || { _xsub_fail "Заголовки запроса: $XSUB_WHY"; return 1; }
    rm -f "$d/body" "$d/headers" "$d/perr"
    _xsub_fetch "$1" "$2" "$d" "$d/h.$v"; rc=$?
    (( rc == 1 )) && { _xsub_fail "$XSUB_WHY"; return 1; }
    if (( rc == 0 )); then
      py xray-sub-parse "$d/body" "$d/parsed.json" "$(_xsub_pfx)" "$XRAY_CONF" "$(_xsub_all).ids" 2>"$d/perr" && { got="$v"; break; }
      why=$(tail -1 "$d/perr")
    else
      why="$XSUB_WHY"
    fi
    (( ${#tries[@]} > 1 )) && info "$(_xsub_label "$v"): $why"
  done
  if [[ -z "$got" ]]; then
    if (( ${#tries[@]} > 1 )); then _xsub_fail "Серверы не пришли ни одному приложению: $why"
    elif (( rc == 2 )); then _xsub_fail "Подписка не скачалась: $why"
    else _xsub_fail "Подписка: $why"; fi
    return 1
  fi
  (( ${#tries[@]} > 1 )) && ok "Серверы пришли: $(_xsub_label "$got")"
  [[ "$got" == saved ]] || app=("APPGOT=$got" "HEADERS=$(base64 -w0 < "$d/h.$got")")
  # Исключённые серверы (руками и фильтром по имени) — не выходы; список всех — для выбора
  tr ',' '\n' <<< "$(_xsub_get SKIP)" > "$d/skip"
  # Список с галочками — на место только с удачным обновлением: неудача исключений откатывает их
  if ! py xray-sub-skip "$d/parsed.json" "$d/all" "$d/skip" "$(_xsub_get FILTER)" 2>"$d/perr"; then
    _xsub_fail "Подписка: $(tail -1 "$d/perr")"; return 1
  fi
  bad=$(_xsub_probe "$d/parsed.json") || { _xsub_fail "Серверы подписки не проверены"; return 1; }
  [[ -n "$bad" ]] && warn "Этот Xray не принимает серверы: $(paste -sd, <<< "$bad" | sed 's/,/, /g')"
  n=$(_xsub_count "$d/parsed.json") || n=0
  (( n > 0 )) || { _xsub_fail "Ни один сервер подписки не принят этим Xray — обнови Xray (Установить / обновить)"; return 1; }
  # С этими же серверами туннель недавно не поднялся — работающий по таймеру не
  # останавливать каждый час заново: снова через 6 часов, когда список сменится или руками
  sum=$(py xray-sub-hash "$d/parsed.json") || sum=""
  if [[ -n "${XSUB_AUTO:-}" && -n "$sum" && "$sum" == "$(_xsub_get REJECT)" ]] && xray_is_up && ! xray_fail >/dev/null \
     && (( $(date +%s) - $(_xsub_num REJECTED) < 21600 )); then
    _xsub_fail "Туннель с серверами подписки не поднялся (через них не идёт трафик) — оставлены прежние, новая попытка позже"; return 1
  fi
  mkdir -p "$d/bak" && cp -a "$XRAY_CONF" "$d/bak/config.json" || return 1
  for f in "$XRAY_SUB_LIST" "$XRAY_PEERS" "$XRAY_PEERS.wgobf"; do [[ -f "$f" ]] && cp -a "$f" "$d/bak/"; done
  if ! res=$(py xray-sub-apply "$XRAY_CONF" "$d/parsed.json" "$XRAY_SUB_LIST" "$(_xsub_pfx)"); then
    _xsub_rollback "$d/bak"; _xsub_fail "Конфиг Xray не записан"; return 1
  fi
  changed=$(python3 -I -c 'import json,sys; d=json.loads(sys.argv[1]); print(int(d["changed"])); print("\n".join(d["gone"]))' "$res")
  mapfile -t gone < <(tail -n +2 <<< "$changed" | grep .)
  changed=$(head -1 <<< "$changed")
  (( ${#gone[@]} )) && moved=$(_xray_peers_untag "${gone[@]}")
  if ! _xray_prepare || ! why=$(xray_test); then
    _xsub_rollback "$d/bak"
    _xsub_fail "Xray не принял конфиг с подпиской — оставлены прежние выходы${why:+: $(head -1 <<< "$why")}"; return 1
  fi
  if (( changed )) && _xray_enabled; then
    info "Серверы подписки поменялись — перезапускаю туннель"
    log_info "xray: подписка — серверы поменялись, перезапуск туннеля"
    if ! xray_restart; then
      _xsub_rollback "$d/bak"; _xray_prepare || true
      warn "Туннель с новыми серверами не поднялся — возвращаю прежние"
      # Запомнить и когда не поднялись оба (сеть, провайдер): туннель на прежних
      # вернёт сторож, и рвать его ради того же списка каждый час нельзя
      [[ -n "$sum" ]] && _xsub_set "REJECT=$sum" "REJECTED=$(date +%s)"
      if ! xray_up; then _xsub_fail "Туннель не поднялся ни с новыми серверами подписки, ни с прежними — Xray остаётся включённым, пробую вернуть прежние раз в 5 минут"; return 1; fi
      _xsub_fail "Туннель с серверами подписки не поднялся (через них не идёт трафик) — оставлены прежние"; return 1
    fi
  fi
  mapfile -t meta < <(py xray-sub-meta "$d/headers")
  write_file "$(_xsub_all)" 600 < "$d/all"
  write_file "$(_xsub_all).ids" 600 < "$d/all.ids"
  _xsub_set "${meta[@]}" "${app[@]}" "COUNT=$n" "SKIPPED=$(python3 -I -c 'import json,sys; print(int(json.load(open(sys.argv[1])).get("skipped", 0)))' "$d/parsed.json")" \
    "UPDATED=$(date +%s)" "CHECKED=$(date +%s)" "ERROR=" "REJECT=" "REJECTED=0" \
    "EXCL=$(python3 -I -c 'import json,sys; print(int(json.load(open(sys.argv[1])).get("excluded", 0)))' "$d/parsed.json")"
  ok "Подписка: серверов $n$( (( changed )) || echo ", без изменений")$( (( $(_xsub_num EXCL) )) && echo ", исключено $(_xsub_num EXCL)")"
  (( ${moved:-0} )) && info "Клиенты ушедших серверов ($moved) — на выходе по умолчанию"
  return 0
}

# Задать подписку (сменить адрес): сразу скачивается и применяется; не вышло —
# прежняя подписка остаётся как была.
xray_sub_set() {  # адрес [insecure]
  local url ins=0 rc=0
  [[ "${2:-}" == insecure ]] && ins=1
  xray_installed || { err "Сначала установи Xray"; return 1; }
  _xsub_url_norm "$1" || return 1
  url="$XSUB_URL"
  [[ "$url" == "$1" ]] || info "Ссылка приложения — из неё взят адрес подписки"
  _xsub_url_ok "$url" "$ins" || return $?
  (( ins )) && warn "Подписка по http: её могут подменить по дороге"
  _xray_sub_sync "$url" "$ins" "$(_xsub_tries "$(_xsub_app)")" || return 1
  _xsub_set "URL=$url" "INSECURE=$ins"
  _xray_sub_timer on
  xray_check || true
  touch "$XRAY_DIR/.sub-heal" 2>/dev/null || true
  log_info "xray: подписка $(xray_sub_site "$url")"
  info "Обновление: $(xray_sub_every_text)"
  return "$rc"
}

# Исключить серверы подписки: руками (теги) и фильтром по имени (слова через
# запятую). Подписка задана — сразу скачивается заново сохранёнными
# заголовками; не вышло — всё как было. Исключённые не становятся выходами и
# не возвращаются при обновлении; их клиенты — на выход по умолчанию.
xray_sub_skip() {  # фильтр [тег…]
  local flt="$1" t tags=() old_s old_f url ins
  shift
  flt="${flt//[[:cntrl:]\\]/ }"; flt="${flt#"${flt%%[![:space:]]*}"}"; flt="${flt%"${flt##*[![:space:]]}"}"
  (( ${#flt} <= 200 )) || { err "Фильтр — не длиннее 200 знаков"; return 1; }
  for t in "$@"; do
    [[ "$t" == "$(_xsub_pfx)"* && "$t" =~ ^sub[2-9]?_[A-Za-z0-9_]{1,80}$ ]] || { err "Не тег сервера этой подписки: ${t:0:40}"; return 1; }
    tags+=("$t")
  done
  old_s=$(_xsub_get SKIP); old_f=$(_xsub_get FILTER)
  _xsub_set "SKIP=$(IFS=,; echo "${tags[*]}")" "FILTER=$flt"
  if xray_sub_on; then
    xray_installed || { err "Xray не установлен"; return 1; }
    url=$(_xsub_get URL); ins=0; [[ "$(_xsub_get INSECURE)" == 1 ]] && ins=1
    if ! _xsub_url_ok "$url" "$ins" || ! _xray_sub_sync "$url" "$ins" saved; then
      _xsub_set "SKIP=$old_s" "FILTER=$old_f"
      warn "Исключения не применены — подписка как была"
      return 1
    fi
  else
    ok "Исключения запомнены — сработают, когда задашь адрес подписки"
  fi
  log_info "xray: подписка — исключено руками ${#tags[@]}${flt:+, фильтр «$flt»}"
  return 0
}

# Каким приложением представляться провайдеру: auto|v2rayn|happ|incy|custom
# (свои заголовки — файлом). Подписка задана — сразу скачивается заново; не
# вышло — всё остаётся как было. Не задана — запоминается до адреса.
xray_sub_app() {  # приложение [файл заголовков]
  local m="$1" d="" url ins cb=""
  case "$m" in
    auto|v2rayn|happ|incy|v2raytun|custom) ;;
    *) err "Приложение: auto|v2rayn|happ|incy|v2raytun|custom"; return 1 ;;
  esac
  if [[ "$m" == custom ]]; then
    mktmp d -d || return 1
    _xsub_hdr_clean "${2:-/dev/null}" "$d/custom" || { _xsub_fail "Свои заголовки: $XSUB_WHY"; return 1; }
    cb=$(base64 -w0 < "$d/custom")
  fi
  if ! xray_sub_on; then
    _xsub_set "APP=$m" ${cb:+"CUSTOM=$cb"} "APPGOT=" "HEADERS="
    ok "Приложение: $(_xsub_label "$m") — сработает, когда задашь адрес подписки"
    return 0
  fi
  xray_installed || { err "Xray не установлен"; return 1; }
  url=$(_xsub_get URL); ins=0; [[ "$(_xsub_get INSECURE)" == 1 ]] && ins=1
  _xsub_url_ok "$url" "$ins" || return 1
  if ! _xray_sub_sync "$url" "$ins" "$(_xsub_tries "$m")" "${d:+$d/custom}"; then
    warn "Приложение не сменилось — подписка как была"
    return 1
  fi
  _xsub_set "APP=$m" ${cb:+"CUSTOM=$cb"}
  log_info "xray: подписка — приложение $(_xsub_label "$m")"
  xray_check || true
  return 0
}

# Как часто обновлять (ч): своё (EVERY: 1…24; 0 — только вручную), иначе — как
# велит подписка (profile-update-interval), иначе — раз в $XRAY_SUB_EVERY ч
xray_sub_every() {
  local h e; e=$(_xsub_get EVERY)
  if [[ "$e" =~ ^([0-9]|1[0-9]|2[0-4])$ ]]; then echo "$((10#$e))"; return 0; fi
  h=$(_xsub_num INTERVAL)
  (( h >= 1 && h <= 24 )) && echo "$h" || echo "$XRAY_SUB_EVERY"
}
# Подпись интервала: «раз в 6 ч» / «только вручную»
xray_sub_every_text() { local h; h=$(xray_sub_every); (( h )) && echo "раз в $h ч" || echo "только вручную"; }

# Своё время обновления: auto — как велит подписка; 0 — только вручную; 1…24 ч
xray_sub_every_set() {  # auto|0…24
  local v="${1:-}"
  case "$v" in
    auto|"") _xsub_set "EVERY=" ;;
    *) [[ "$v" =~ ^([0-9]|1[0-9]|2[0-4])$ ]] || { err "Обновление: auto, 0 (только вручную) или 1…24 часа"; return 1; }
       _xsub_set "EVERY=$((10#$v))" ;;
  esac
  ok "Подписка: обновление $(xray_sub_every_text)$([[ -z "$(_xsub_get EVERY)" ]] && echo " (как велит подписка)")"
}

# Срок: прошёл интервал с удачного обновления; не чаще раза в час (и после неудачи)
_xsub_due() {
  local now; now=$(date +%s)
  (( $(xray_sub_every) > 0 )) || return 1          # только вручную
  (( now - $(_xsub_num CHECKED) >= 3300 )) || return 1
  (( now - $(_xsub_num UPDATED) >= $(xray_sub_every) * 3600 - 300 ))
}

# Таймер: все подписки, у которых подошёл срок
xray_sub_update_all() {
  local id rc=0
  for id in $(xray_sub_ids); do _xsub_use "$id"; xray_sub_update auto || rc=1; done
  _xsub_use 1
  return "$rc"
}

xray_sub_update() {  # [auto] — auto: только если подошёл срок (таймер)
  local url ins XSUB_AUTO=""
  xray_installed || { err "Xray не установлен"; return 1; }
  [[ "${1:-}" == auto ]] && XSUB_AUTO=1
  if ! xray_sub_on; then [[ "${1:-}" == auto ]] && return 0; err "Подписка не задана"; return 1; fi
  if [[ "${1:-}" == auto ]]; then
    touch "$XRAY_DIR/.sub-heal" 2>/dev/null || true
    _xsub_due || return 0
  fi
  url=$(_xsub_get URL); ins=0; [[ "$(_xsub_get INSECURE)" == 1 ]] && ins=1
  if _xsub_url_ok "$url" "$ins" && _xray_sub_sync "$url" "$ins" saved; then return 0; fi
  _xsub_set "CHECKED=$(date +%s)" "ERROR=${XSUB_WHY:-не обновилась}"
  log_info "xray: подписка не обновилась — ${XSUB_WHY:-?}"
  return 1
}

# Забыть подписку, но не «устройство»: HWID приложений и метка сборки
# остаются — подписка, заданная снова, придёт к провайдеру тем же устройством,
# а не займёт ещё одно место в лимите устройств
_xsub_forget() {
  local keep
  keep=$(grep -E '^(HWID|HWID_happ|HWID_incy|HWID_v2raytun|HWOWN|STAMP)=' "$XRAY_SUB_CONF" 2>/dev/null)
  if [[ -n "$keep" ]]; then printf '%s\n' "$keep" | write_file "$XRAY_SUB_CONF" 600
  else rm -f "$XRAY_SUB_CONF"; fi
}

# Туннель Xray включён и держится только на серверах подписки
xray_sub_only() { xray_sub_on && _xray_enabled && ! grep -qv "^$(_xsub_pfx)" < <(xray_tags); }

# Убрать подписку и её серверы. Если туннель держится только на них — отказ,
# а с down — туннель выключается (клиенты идут напрямую) и подписка убирается.
xray_sub_off() {  # [down]
  local res changed gone=() subs=() moved=""
  xray_installed || { err "Xray не установлен"; return 1; }
  xray_sub_on || [[ -s "$XRAY_SUB_LIST" ]] || { info "Подписки нет"; return 0; }
  if ! grep -qv "^$(_xsub_pfx)" < <(xray_tags) && _xray_enabled; then
    if [[ "${1:-}" != down ]]; then
      err "Туннель Xray работает только на серверах подписки — сначала выключи его или добавь свой выход ссылкой"
      info "Или убери подписку вместе с туннелем: он выключится, клиенты пойдут напрямую"
      return 1
    fi
    info "Туннель Xray держится только на подписке — выключаю его"
    xray_down
  fi
  res=$(py xray-sub-apply "$XRAY_CONF" - "$XRAY_SUB_LIST" "$(_xsub_pfx)") || { err "Конфиг Xray не записан"; return 1; }
  changed=$(python3 -I -c 'import json,sys; d=json.loads(sys.argv[1]); print(int(d["changed"])); print("\n".join(d["gone"]))' "$res")
  mapfile -t gone < <(tail -n +2 <<< "$changed" | grep .)
  changed=$(head -1 <<< "$changed")
  # Клиенты на любом сервере подписки (и уже удалённом руками) — на выход по умолчанию
  mapfile -t subs < <(cat "$XRAY_PEERS" "$XRAY_PEERS.wgobf" 2>/dev/null | awk -F'|' -v p="$(_xsub_pfx)" 'index($2, p) == 1 {print $2}' | sort -u)
  (( ${#subs[@]} )) && moved=$(_xray_peers_untag "${subs[@]}")
  _xray_prepare || true
  _xsub_forget
  rm -f "$XRAY_SUB_LIST" "$(_xsub_all)" "$(_xsub_all).ids"
  xray_sub_any || { rm -f "$XRAY_DIR/.sub-heal"; _xray_sub_timer off; }
  log_info "xray: подписка убрана"
  ok "Подписка убрана${gone[*]:+, её серверов: ${#gone[@]}}"
  (( ${moved:-0} )) && info "Клиенты её серверов ($moved) — на выходе по умолчанию"
  if (( changed )) && _xray_enabled; then _xray_apply_restart || return 1; fi
  return 0
}

_xray_sub_timer() {  # on|off
  if [[ "$1" == off ]]; then remove_unit "$XRAY_SUB_TIMER" "${XRAY_SUB_TIMER%.timer}.service"; return 0; fi
  write_unit "${XRAY_SUB_TIMER%.timer}.service" <<EOF
[Unit]
Description=AWG Toolza — подписка Xray: обновить, если подошёл срок
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=API_LOCK_WAIT=900
TimeoutStartSec=1200
ExecStart=$SCRIPT_PATH api xray sub update auto
ExecStartPost=-$SCRIPT_PATH api xray check auto
EOF
  write_unit "$XRAY_SUB_TIMER" <<'EOF'
[Unit]
Description=AWG Toolza — подписка Xray: проверка раз в час

[Timer]
OnBootSec=300
OnUnitActiveSec=3600
RandomizedDelaySec=300

[Install]
WantedBy=timers.target
EOF
  systemctl enable --now "$XRAY_SUB_TIMER" &>/dev/null || warn "Таймер подписки не включился"
}

# Сторож: таймера нет (восстановили бэкап, Xray переустановлен) — поставить;
# молчит больше трёх часов — перезапустить
xray_sub_watchdog() {
  local f="$XRAY_DIR/.sub-heal" age
  xray_sub_any && xray_installed || return 0
  if ! unit_enabled "$XRAY_SUB_TIMER"; then _xray_sub_timer on; touch "$f" 2>/dev/null; return 0; fi
  # Служба из прежней версии — без проверки выходов после обновления: переписать
  unit_file_has "${XRAY_SUB_TIMER%.timer}.service" "xray check auto" || _xray_sub_timer on
  [[ -f "$f" ]] || { touch "$f" 2>/dev/null; return 0; }
  age=$(( $(date +%s) - $(stat -c %Y "$f" 2>/dev/null || echo 0) ))
  (( age < 10800 )) && return 0
  touch "$f"
  timer_heal "$XRAY_SUB_TIMER"
}

xray_sub_status() {
  local upd err tot exp
  if ! xray_sub_on; then echo -e "  Подписка  : ${D}○ не задана${N}"; return 0; fi
  upd=$(_xsub_num UPDATED); err=$(_xsub_get ERROR)
  echo -e "  Подписка$( [[ "$XSUB_ID" == 1 ]] && echo "  " || echo " $XSUB_ID"): ${W}$(xray_sub_name)${N} ${D}($(xray_sub_site))${N} — серверов $(_xsub_num COUNT)"
  (( upd )) && echo -e "  ${D}  обновлена $(date -d "@$upd" '+%d.%m %H:%M'), $(xray_sub_every_text)${N}"
  echo -e "  ${D}  приложение: $(xray_sub_app_label)${N}"
  tot=$(_xsub_num TOTAL); exp=$(_xsub_num EXPIRE)
  (( tot )) && echo -e "  ${D}  трафик $(fmt_bytes $(( $(_xsub_num UP) + $(_xsub_num DOWN) ))) из $(fmt_bytes "$tot")${N}"
  (( exp )) && echo -e "  ${D}  действует до $(date -d "@$exp" '+%d.%m.%Y')${N}"
  [[ -n "$err" ]] && echo -e "  ${Y}  ▲ $err${N}"
  return 0
}

# Подписки: какую открыть или добавить новую (одна и не задана — сразу её экран)
do_xray_subs_menu() {
  local ids=() c n i
  xray_installed || { err "Сначала установи Xray"; return 1; }
  mapfile -t ids < <(xray_sub_ids)
  if (( ${#ids[@]} == 0 )); then _xsub_use "$(xray_sub_next)"; do_xray_sub_menu; _xsub_use 1; return; fi
  echo ""
  hdr "Подписки Xray"
  for i in "${!ids[@]}"; do
    _xsub_use "${ids[i]}"
    echo -e "  ${C}$((i + 1)))${N} ${W}$(xray_sub_name)${N} ${D}($(xray_sub_site)) — серверов $(_xsub_num COUNT)${N}"
  done
  n=$(xray_sub_next || true)
  [[ -n "$n" ]] && echo -e "  ${C}a)${N} Добавить подписку"
  echo -e "  ${W}0)${N} ← Назад"
  read_choice c "${C}  Выбор: ${N}" 0 "${#ids[@]}" 0 "$([[ -n "$n" ]] && echo a)"
  case "$c" in
    0) ;;
    a) _xsub_use "$n"; do_xray_sub_menu || true ;;
    *) _xsub_use "${ids[c - 1]}"; do_xray_sub_menu || true ;;
  esac
  _xsub_use 1
}

do_xray_sub_menu() {
  local c url
  xray_installed || { err "Сначала установи Xray"; return 1; }
  echo ""
  hdr "Подписка Xray$( [[ "$XSUB_ID" == 1 ]] || echo " №$XSUB_ID")"
  echo -e "  ${D}Адрес подписки провайдера (3x-ui, Marzban, Remnawave…): её серверы становятся выходами"
  echo -e "  Xray и обновляются сами. Свои выходы (ссылкой) не трогаются.${N}"
  echo ""
  xray_sub_status
  echo ""
  echo -e "  ${C}1)${N} $(xray_sub_on && echo "Сменить адрес" || echo "Задать адрес")"
  echo -e "  ${C}2)${N} Приложение ${D}($(xray_sub_app_label))${N}"
  xray_sub_on && echo -e "  ${C}3)${N} Название ${D}($(xray_sub_name))${N}"
  xray_sub_on && echo -e "  ${C}4)${N} Обновить сейчас"
  xray_sub_on && echo -e "  ${C}5)${N} Убрать подписку ${D}(и её серверы$(xray_sub_only && echo ", туннель выключится"))${N}"
  xray_sub_on && echo -e "  ${C}6)${N} Серверы ${D}(исключить, фильтр по имени; исключено $(_xsub_num EXCL))${N}"
  xray_sub_on && echo -e "  ${C}7)${N} Обновление ${D}($(xray_sub_every_text)$([[ -z "$(_xsub_get EVERY)" ]] && echo ", как велит подписка"))${N}"
  echo -e "  ${W}0)${N} ← Назад"
  read_choice c "${C}  Выбор: ${N}" 0 "$(xray_sub_on && echo 7 || echo 2)" 0
  case "$c" in
    1) read_line url "${C}  Адрес подписки (https://…): ${N}"
       url="${url//[[:space:]]/}"
       [[ -n "$url" ]] || return 0
       _xsub_url_norm "$url" || return 0
       url="$XSUB_URL"
       if [[ "$url" == http://* ]]; then
         warn "Адрес по http: подписку могут подменить по дороге"
         ask_yes "  Всё равно использовать? [y/N]: " n || return 0
         xray_sub_set "$url" insecure
       else
         xray_sub_set "$url"
       fi ;;
    2) xray_sub_app_menu ;;
    3) read_line url "${C}  Название (Enter — как в подписке): ${N}"
       xray_sub_name_set "$url" ;;
    4) xray_sub_update ;;
    6) xray_sub_skip_menu ;;
    7) read_line url "${C}  Часов между обновлениями (1–24), 0 — только вручную, Enter — как велит подписка: ${N}"
       xray_sub_every_set "${url:-auto}" ;;
    5) if xray_sub_only; then
         warn "Туннель Xray держится только на подписке: он выключится, клиенты пойдут напрямую"
         read_confirm "${R}  Убрать подписку и выключить туннель? (введи yes): ${N}" || return 0
         xray_sub_off down
       else
         read_confirm "${R}  Убрать подписку и её серверы? (введи yes): ${N}" || return 0
         xray_sub_off
       fi ;;
  esac
}

# Серверы подписки: номера — снять или вернуть галочку, f — фильтр по имени
xray_sub_skip_menu() {
  local rows=() tags=() names=() man=() flt i ch n t skip=()
  mapfile -t rows < "$(_xsub_all)" 2>/dev/null
  (( ${#rows[@]} )) || { info "Список серверов появится после обновления подписки"; return 0; }
  for i in "${!rows[@]}"; do
    IFS=$'\x1f' read -r "tags[i]" "names[i]" "man[i]" _ <<< "${rows[i]//$'\t'/$'\x1f'}"
  done
  flt=$(_xsub_get FILTER)
  while true; do
    echo ""
    hdr "Серверы подписки"
    echo -e "  ${D}Снятые [ ] и скрытые фильтром [~] не становятся выходами и не возвращаются при обновлении.${N}"
    echo -e "  Фильтр: ${W}${flt:-нет}${N}"
    for i in "${!tags[@]}"; do
      ch="✓"; [[ "${man[i]}" == 1 ]] && ch=" "
      for t in $(tr ',|' '  ' <<< "${flt,,}"); do [[ "${names[i],,}" == *"$t"* ]] && ch="~"; done
      printf "  %3d) [%s] %s\n" $((i + 1)) "$ch" "${names[i]}"
    done
    read_line n "${C}  Номера через пробел — снять/вернуть; f — фильтр; Enter — применить; 0 — отмена: ${N}"
    case "$n" in
      0) return 0 ;;
      "") break ;;
      f|F) read_line flt "${C}  Части имени через запятую (Enter — без фильтра): ${N}" ;;
      *) for t in $n; do
           [[ "$t" =~ ^[0-9]+$ ]] && (( t >= 1 && t <= ${#tags[@]} )) || continue
           if [[ "${man[t - 1]}" == 1 ]]; then man[t - 1]=0; else man[t - 1]=1; fi
         done ;;
    esac
  done
  for i in "${!tags[@]}"; do [[ "${man[i]}" == 1 ]] && skip+=("${tags[i]}"); done
  xray_sub_skip "$flt" "${skip[@]}"
}

xray_sub_app_menu() {
  local c apps=(auto v2rayn happ incy v2raytun custom) f line n=0
  echo ""
  hdr "Подписка: приложение"
  echo -e "  ${D}Провайдер отдаёт серверы только «своим» приложениям — остальным заглушки"
  echo -e "  или ошибку. Тулза представится выбранным приложением.${N}"
  echo -e "  Сейчас: ${W}$(xray_sub_app_label)${N}"
  _xsub_hdr_show | sed "s/^/    /"
  echo ""
  echo -e "  ${C}1)${N} Авто ${D}— подобрать: v2rayN, Happ, INCY, v2RayTun${N}"
  echo -e "  ${C}2)${N} v2rayN"
  echo -e "  ${C}3)${N} Happ ${D}(iOS)${N}"
  echo -e "  ${C}4)${N} INCY ${D}(Android)${N}"
  echo -e "  ${C}5)${N} v2RayTun ${D}(Android)${N}"
  echo -e "  ${C}6)${N} Свои заголовки"
  echo -e "  ${W}0)${N} ← Назад"
  echo -e "  ${D}Happ, INCY и v2RayTun — с HWID, как настоящие: у каждого свой и постоянный"
  echo -e "  (удаление подписки его не сбрасывает) — провайдер видит одно устройство.${N}"
  read_choice c "${C}  Выбор: ${N}" 0 6 0
  (( c )) || return 0
  if (( c == 6 )); then
    mktmp f || return 1
    echo -e "  ${D}По строке «Имя: значение», например User-Agent: Happ/5.5.0. Пустая строка — конец.${N}"
    while (( n < 20 )); do
      read_line line "  > "
      [[ -n "$line" ]] || break
      printf '%s\n' "$line" >> "$f"; n=$((n + 1))
    done
    (( n )) || return 0
    xray_sub_app custom "$f"
    return
  fi
  xray_sub_app "${apps[$((c - 1))]}"
}

# ── Маршрутизация (awg-xray-routing.service) ──────────────
xray_routing_run() {
  local i nat="" end
  if [[ "${1:-}" == stop ]]; then rt_down "$XRAY_IF" "$XRAY_TABLE"; return 0; fi
  # Inbound tun самого Xray выбирает выход клиента по его адресу — без NAT
  grep -qx 'tun_mode=native' "$XRAY_STATE" 2>/dev/null && nat=nonat
  for i in $(seq 1 40); do ip link show "$XRAY_IF" &>/dev/null && break; sleep 0.5; done
  ip link show "$XRAY_IF" &>/dev/null || { echo "$XRAY_IF не появился" >&2; return 1; }
  ip addr add "$XRAY_TUN_ADDR" dev "$XRAY_IF" 2>/dev/null || true
  ip link set "$XRAY_IF" up
  # Мёртвый выход — не повод оставить клиентов без интернета: ждём около двух
  # минут (при загрузке сеть поднимается не сразу; служба ждёт 180 с), потом идём напрямую.
  end=$((SECONDS + ${XRAY_ROUTE_WAIT:-100}))      # XRAY_ROUTE_WAIT — для тестов
  while true; do
    if socks_probe "$XRAY_SOCKS" >/dev/null; then
      rt_up "$XRAY_IF" "$XRAY_TABLE" "$XRAY_PEERS" "" "$nat" || return 1
      rm -f "$XRAY_STATE.fail"
      return 0
    fi
    (( SECONDS < end )) || break
    sleep 5
  done
  _xray_fail_set notraffic "через выход трафик не идёт"
  echo "через Xray трафик не идёт — клиенты Xray не переведены в туннель" >&2
  echo "$XRAY_CHECK_HINT (Туннели → Xray → Диагностика)" >&2
  return 1
}

_xray_emit_routing() {
  emit_script "$XRAY_ROUTING_SCRIPT" 'xray_routing_run "$@"' XRAY_IF XRAY_TABLE XRAY_PEERS XRAY_STATE \
    XRAY_TUN_ADDR XRAY_SOCKS XRAY_CHECK_HINT socks_probe _xray_fail_set "${RT_FUNCS[@]}" xray_routing_run
}

_xray_write_units() {  # режим
  local mode="$1" after="$XRAY_UNIT"
  _xray_emit_routing || return 1
  write_unit "$XRAY_UNIT" <<EOF
[Unit]
Description=AWG Toolza — Xray
After=network-online.target awg-quick@awg0.service
Wants=network-online.target
ConditionPathExists=$XRAY_STATE

[Service]
ExecStart=$XRAY_BIN run -c $XRAY_CONF
# После перезапуска Xray (в том числе автоматического) xray0 создаётся
# заново, а маршрут в таблице 201 умирает вместе со старым интерфейсом.
ExecStartPost=-/usr/bin/systemctl --no-block restart $XRAY_ROUTING_UNIT
Restart=on-failure
RestartSec=5
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF
  if [[ "$mode" == tun2socks ]]; then
    after="$XRAY_UNIT $XRAY_TUN_UNIT"
    # Флаги только в длинной форме: pflag на «-device» печатает usage и
    # выходит с кодом 0 — юнит «работает» без интерфейса.
    write_unit "$XRAY_TUN_UNIT" <<EOF
[Unit]
Description=AWG Toolza — xray0 через tun2socks
After=$XRAY_UNIT
PartOf=$XRAY_UNIT
ConditionPathExists=$XRAY_STATE

[Service]
ExecStart=$T2S_BIN --device tun://$XRAY_IF --proxy socks5://$XRAY_SOCKS --loglevel warn
# Упавший tun2socks поднимается сам, но xray0 — уже новый: маршруты — заново
ExecStartPost=-/usr/bin/systemctl --no-block restart $XRAY_ROUTING_UNIT
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  else
    remove_unit "$XRAY_TUN_UNIT"
  fi
  # Условие — то же, что у Xray: без него при выключенном Xray (юниты включены,
  # состояния нет — например, после восстановления бэкапа) загрузка ждала xray0
  # ~20 с и юнит падал. PartOf пропущенного Xray этого не останавливает.
  write_unit "$XRAY_ROUTING_UNIT" <<EOF
[Unit]
Description=AWG Toolza — маршруты клиентов в Xray
After=$after awg-quick@awg0.service
PartOf=$XRAY_UNIT
ConditionPathExists=$XRAY_STATE

[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=180
ExecStart=$XRAY_ROUTING_SCRIPT start
ExecStop=$XRAY_ROUTING_SCRIPT stop

[Install]
WantedBy=multi-user.target
EOF
}

# ── Включение / выключение ────────────────────────────────
# Остановить Xray, не выключая: состояние и автозапуск остаются — в режиме
# «блокировать» клиенты ждут его, а не уходят напрямую.
_xray_halt() {
  systemctl stop "$XRAY_ROUTING_UNIT" &>/dev/null || true
  systemctl stop "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  systemctl reset-failed "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  # ExecStop маршрутов уже удержал клиентов — второй раз ни к чему
  if rt_held "$XRAY_TABLE" && ! rt_table_live "$XRAY_TABLE"; then rt_fw_down "$XRAY_IF"
  else rt_down "$XRAY_IF" "$XRAY_TABLE"; fi
  ip link del "$XRAY_IF" &>/dev/null || true
}

# Не поднялся: был включён (перезапуск, повторное «Включить») — остаётся
# включённым: «блокировать» держит клиентов, а сторож пробует раз в пять минут.
# Включали впервые — выключается совсем.
xray_up() {
  local had="" XRAY_WHY="" kind=down
  server_exists || { err "Сначала создай сервер"; return 1; }
  xray_installed || { err "Сначала установи Xray"; return 1; }
  xray_is_up && { info "Xray уже включён"; return 0; }
  tunnel_guard xray || return 1
  [[ -f "$XRAY_STATE" ]] && had=1
  if _xray_up_run; then
    rm -f "$XRAY_STATE.fail"
    log_info "xray: туннель включён"
    tunnel_fallen_off xray
    _tunfail_units || true
    ok "Xray включён ($(xray_state_get tun_mode)): клиентов через туннель — $(grep -c . "$XRAY_PEERS" || true)"
    return 0
  fi
  if [[ -z "$had" ]]; then
    log_warn "xray: туннель не включился — ${XRAY_WHY:-причина неизвестна}"
    [[ -f "$XRAY_STATE" ]] || return 1
    xray_down quiet
    info "Клиенты остались на прямом маршруте"
    return 1
  fi
  _xray_halt
  [[ "$XRAY_WHY" != *"трафик не идёт"* ]] || kind=notraffic
  _xray_fail_set "$kind" "${XRAY_WHY:-не запустился}"
  # Сторож — единственный, кто вернёт его без человека: сброшен — поставить
  _tunfail_units || true
  log_warn "xray: туннель не поднялся — ${XRAY_WHY:-причина неизвестна}; остаётся включённым, пробую вернуть раз в 5 минут"
  if [[ "$(rt_fail_mode xray)" == block ]]; then
    warn "Xray остаётся включённым: клиенты ждут его без интернета (режим «блокировать»), сторож пробует вернуть раз в 5 минут"
    info "Выключи Xray — клиенты пойдут напрямую"
  else warn "Xray остаётся включённым: клиенты пока идут напрямую, сторож пробует вернуть его раз в 5 минут"; fi
  return 1
}

_xray_up_run() {
  local mode=native why owners i units
  [[ -n "$(xray_tags)" ]] || { XRAY_WHY="нет ни одного выхода"; err "Нет ни одного выхода — добавь выход ссылкой"; return 1; }
  if ! xray_tun_supported; then
    mode=tun2socks
    info "Эта сборка Xray без inbound tun — xray0 поднимет tun2socks"
    t2s_install_bin || { XRAY_WHY="не скачался tun2socks"; return 1; }
  fi
  peers_sync "$XRAY_PEERS"; peers_seed "$XRAY_PEERS"
  py xray-prepare "$XRAY_CONF" "$mode" "$XRAY_PEERS" || { XRAY_WHY="конфиг не собрался"; err "Не удалось подготовить конфиг"; return 1; }
  # Прежние версии запускали Xray временными юнитами с теми же именами
  systemctl stop "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  systemctl reset-failed "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  owners=$(xray_port_owners)
  if [[ -n "$owners" ]]; then
    XRAY_WHY="$XRAY_SOCKS занят другим процессом"
    err "$XRAY_SOCKS уже занят — Xray не запустится:"
    sed 's/^/      /' <<< "$owners"
    info "Если это забытый ручной запуск: pkill -f 'xray run'"
    return 1
  fi
  if ! why=$(xray_test); then
    XRAY_WHY="Xray отверг конфиг"
    err "Xray отверг конфиг:"
    sed 's/^/      /' <<< "$why"
    info "Разбор по выходам — «Диагностика»"
    return 1
  fi
  printf 'active\nclient_net=%s\niface=%s\ntun_dev=%s\ntun_mode=%s\n' \
    "$(server_net)" "$(uplink_iface)" "$XRAY_IF" "$mode" | write_file "$XRAY_STATE" 644
  _xray_write_units "$mode" || return 1
  units=("$XRAY_UNIT")
  [[ "$mode" == tun2socks ]] && units+=("$XRAY_TUN_UNIT")
  systemctl start "${units[@]}" &>/dev/null
  for i in $(seq 1 20); do ip link show "$XRAY_IF" &>/dev/null && break; sleep 0.5; done
  if ! unit_active "$XRAY_UNIT" || ! ip link show "$XRAY_IF" &>/dev/null; then
    XRAY_WHY="Xray не поднял $XRAY_IF"
    err "Xray не поднял $XRAY_IF: journalctl -u $XRAY_UNIT -n 30"
    return 1
  fi
  info "Проверяю, идёт ли трафик через Xray..."
  if ! why=$(socks_probe "$XRAY_SOCKS"); then
    XRAY_WHY="через выход трафик не идёт (ответ: $why)"
    err "Через Xray трафик не идёт (ответ: $why)"
    info "${XRAY_CHECK_HINT^}"
    return 1
  fi
  systemctl start "$XRAY_ROUTING_UNIT" || { XRAY_WHY="маршруты не применились"; err "Маршруты не применились: journalctl -u $XRAY_ROUTING_UNIT"; return 1; }
  systemctl enable "${units[@]}" "$XRAY_ROUTING_UNIT" &>/dev/null
  return 0
}

xray_down() {
  # Состояние — раньше остановки: ExecStop маршрутов в режиме «блокировать»
  # иначе удержал бы клиентов, а ConditionPathExists не даст Xray стартовать
  # В журнал — и кто выключил: «сам выключился» иначе не разобрать
  [[ -f "$XRAY_STATE" ]] && log_info "xray: туннель выключен (${FUNCNAME[1]:-?})"
  rm -f "$XRAY_STATE" "$XRAY_STATE.fail"
  systemctl stop "$XRAY_ROUTING_UNIT" &>/dev/null || true
  systemctl disable "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  systemctl stop "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  systemctl reset-failed "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$XRAY_UNIT" &>/dev/null || true
  rt_down "$XRAY_IF" "$XRAY_TABLE"
  ip link del "$XRAY_IF" &>/dev/null || true
  [[ "${1:-}" == quiet ]] || ok "Xray выключен — клиенты идут напрямую"
}

# Перезапуск: включённый остаётся включённым и при неудаче (xray_up)
xray_restart() {
  # Работает без файла состояния (стёрт) — всё равно включён: перезапуск не выключает
  if [[ ! -f "$XRAY_STATE" ]] && xray_is_up; then echo active | write_file "$XRAY_STATE" 644; fi
  if [[ -f "$XRAY_STATE" ]]; then _xray_halt; else xray_down quiet; fi
  xray_up
}

xray_remove() {
  read_confirm "${R}  Удалить Xray (бинарь, конфиг с выходами, службы)? (введи yes): ${N}" || return 0
  xray_uninstall
}

xray_uninstall() {
  xray_down quiet
  remove_unit "$XRAY_ROUTING_UNIT" "$XRAY_TUN_UNIT" "$XRAY_UNIT" awg-xray-rugeo.timer awg-xray-rugeo.service \
    "$XRAY_SUB_TIMER" "${XRAY_SUB_TIMER%.timer}.service"
  rm -rf "$XRAY_DIR" "$XRAY_BIN" "$XRAY_ROUTING_SCRIPT" \
    "$XRAY_ASSET_DIR"/geoip.dat "$XRAY_ASSET_DIR"/geosite.dat "$XRAY_ASSET_DIR"/geo{ip,site}_RU.dat
  ok "Xray удалён"
}

# ── Статус и диагностика ──────────────────────────────────
xray_status() {
  local n total name tag fail t gone why=""
  if ! xray_installed; then echo -e "  Xray      : ${D}○ не установлен${N}"; return 0; fi
  _xray_facts
  echo -e "  Версия    : $(xray_version)"
  fail=$(xray_fail)
  if [[ -n "$fail" ]]; then why=$(xray_fail_why); fi
  if [[ "$fail" == notraffic ]]; then
    echo -e "  Туннель   : ${R}▲ включён, но через выход трафик не идёт${N} — клиенты Xray не в туннеле"
    echo -e "  ${D}  ${XRAY_CHECK_HINT^}${N}"
  elif ip link show "$XRAY_IF" &>/dev/null; then
    echo -e "  Туннель   : ${G}● включён${N} ${D}($(xray_state_get tun_mode))${N}"
    n=$(grep -c . "$XRAY_PEERS" 2>/dev/null || true); total=$(clients_name_ip | wc -l)
    echo -e "  Клиентов  : ${W}${n:-0}${N} из $total через Xray"
  elif [[ -f "$XRAY_STATE" ]]; then
    echo -e "  Туннель   : ${R}▲ включён, но не запущен${N} — «Перезапустить»; не поднимется — «Диагностика»"
  else
    echo -e "  Туннель   : ${D}○ выключен${N}"
  fi
  [[ -z "$why" ]] || echo -e "  ${D}  Причина: $why. Тулза сама пробует вернуть его раз в 5 минут${N}"
  if (( ${#_XF_TAGS[@]} > 6 )); then
    echo -e "  Выходы    : ${W}${#_XF_TAGS[@]}${N} ${D}($(printf '%s\n' "${_XF_TAGS[@]}" | grep -cE '^sub[2-9]?_') из подписок)${N}"
  else echo -e "  Выходы    : ${W}${_XF_TAGS[*]:-нет}${N}"; fi
  _xray_check_line
  echo -e "  Балансир  : $_XF_BAL"
  if [[ "$_XF_BAL" == leastPing || "$_XF_BAL" == leastLoad ]] && [[ -n "$_XF_LINE" ]]; then
    echo -e "  Проверка  : ${W}$_XF_LINE${N}"
  fi
  if (( ${#_XF_TAGS[@]} )); then
    if [[ "$_XF_MAIN" == balancer ]]; then echo -e "  По умолч. : ${W}балансировщик${N}"
    else echo -e "  По умолч. : ${W}$_XF_MAIN${N}"; fi
  fi
  xray_client_outs | while IFS='|' read -r name _ tag; do
    gone=" (выхода нет — по умолчанию)"
    for t in "${_XF_TAGS[@]}"; do [[ "$t" == "$tag" ]] && gone=""; done
    echo -e "  ${D}  $name → $tag$gone${N}"
  done
  xray_ru_on && echo -e "  РФ-сайты  : ${G}напрямую${N}"
  local id
  for id in $(xray_sub_ids); do _xsub_use "$id"; xray_sub_status; done
  _xsub_use 1
  return 0
}

# ── Проверка выходов ──────────────────────────────────────
# Каждый выход (все или названные) — своим входом SOCKS в одном временном Xray
# на свободных портах: рабочий туннель не трогается. Через каждый — запрос к
# XRAY_CHECK_URL (реальная задержка), до сервера — TCP (пинг); по 8 разом.
# Итог — в $XRAY_DIR/check.tsv: «тег, мс через выход (0 — не ответил), мс TCP
# (0 — не соединился), когда»; статус показывает его у выходов. auto — не чаще
# раза в 50 минут (таймер подписки), но сразу, если серверы с тех пор менялись.
# XRAY_CHECK_BASE — первый порт (тесты).
xray_check() {  # [auto] [ТЕГ…]
  local auto=0 f="$XRAY_DIR/check.tsv" d base last pid="" i try now all ok=0 tag ms best="" bms=0 dead=() nm bal
  [[ "${1:-}" == auto ]] && { auto=1; shift; }
  if ! xray_installed; then (( auto )) && return 0; err "Xray не установлен"; return 1; fi
  if (( auto )) && [[ -f "$f" && ! "$XRAY_CONF" -nt "$f" ]] && (( $(date +%s) - $(stat -c %Y "$f" 2>/dev/null || echo 0) < 3000 )); then return 0; fi
  mktmp d -d || return 1
  for try in 1 2 3; do
    base=${XRAY_CHECK_BASE:-$(( 41000 + RANDOM % 15000 ))}
    py xray-check-conf "$XRAY_CONF" "$d/c.json" "$base" "$@" > "$d/map" || { err "Конфиг проверки не собран"; return 1; }
    if [[ ! -s "$d/map" ]]; then (( auto )) || info "Выходов нет — проверять нечего"; return 0; fi
    "$XRAY_BIN" run -c "$d/c.json" > "$d/xlog" 2>&1 &
    pid=$!
    # Ждём последний вход, а не первый: с сотней выходов на слабом VPS Xray
    # запускается не мгновенно, и ещё не открытые входы сошли бы за «не отвечает»
    last=$(tail -1 "$d/map" | cut -f2)
    for i in $(seq 1 100); do
      kill -0 "$pid" 2>/dev/null || break
      if (: < "/dev/tcp/127.0.0.1/$last") 2>/dev/null; then break 2; fi
      sleep 0.2
    done
    kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
    pid=""
  done
  if [[ -z "$pid" ]]; then err "Xray для проверки не запустился: $(tail -1 "$d/xlog" 2>/dev/null)"; return 1; fi
  all=$(grep -c . "$d/map")
  (( auto )) || info "Проверяю выходы ($all): запрос через каждый и пинг до сервера…"
  py xray-check-run "$d/map" "$XRAY_CHECK_URL" > "$d/res"
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
  now=$(date +%s)
  # Прежние итоги выходов, которых не проверяли, остаются; ушедших выходов — нет
  xray_tags > "$d/tags"
  { awk -F'\t' 'FILENAME == ARGV[1] {have[$1] = 1; next} FILENAME == ARGV[2] {n[$1] = 1; next}
                 ($1 in have) && !($1 in n)' "$d/tags" "$d/res" "$f" 2>/dev/null
    awk -F'\t' -v t="$now" 'NF == 3 {print $1 "\t" $2 "\t" $3 "\t" t}' "$d/res"; } | write_file "$f" 644
  while IFS=$'\t' read -r tag ms _; do
    nm=$(xray_out_name "$tag")
    if (( ms > 0 )); then
      ok=$((ok + 1))
      if (( bms == 0 || ms < bms )); then bms=$ms; best=$nm; fi
    else dead+=("$nm"); fi
  done < "$d/res"
  (( auto )) && { log_info "xray: проверка выходов — отвечают $ok из $all"; return 0; }
  if (( ok )); then ok "Отвечают $ok из $all, быстрее всех — $best ($bms мс)"
  else err "Не отвечает ни один выход из $all"; fi
  (( ${#dead[@]} )) && warn "Не отвечают: $(printf '%s, ' "${dead[@]:0:8}" | sed 's/, $//')$( (( ${#dead[@]} > 8 )) && echo " и ещё $(( ${#dead[@]} - 8 ))")"
  # random и roundRobin отдают соединения всем выходам подряд, и неживым тоже
  if (( ok && ${#dead[@]} )); then
    bal=$(py xray-balancer-get "$XRAY_CONF" 2>/dev/null)
    [[ "$bal" == random || "$bal" == roundRobin ]] \
      && warn "Балансировщик $bal отдаёт клиентов и неотвечающим выходам — сайты будут открываться через раз. Переключи его на leastPing: он выбирает только живые"
  fi
  return 0
}

# Итог последней проверки выходов строкой статуса (из карточек выходов; awk —
# пустое имя не сдвигает поля, как IFS с табуляцией)
_xray_check_line() {
  local all=0 ok=0 last=0 best="" bms=0 t
  (( ${#_XF_OUTS[@]} )) || return 0
  read -r all ok last bms best < <(printf '%s\n' "${_XF_OUTS[@]}" | awk -F'\t' '
    $10 > 0 { all++; if ($10 > last) last = $10
              if ($8 > 0) { ok++; if (!bms || $8 < bms) { bms = $8; best = $1 } } }
    END { print all + 0, ok + 0, last + 0, bms + 0, best }')
  (( all )) || return 0
  t=$(date -d "@$last" '+%d.%m %H:%M')
  if (( ok )); then echo -e "  Проверка  : ${W}отвечают $ok из $all${N} ${D}· быстрее всех $(xray_out_name "$best") ($bms мс) · $t${N}"
  else echo -e "  Проверка  : ${R}не отвечает ни один из $all${N} ${D}· $t${N}"; fi
}

# Имя выхода: у сервера подписки — из неё, иначе тег
xray_out_name() {  # тег
  local n="" l f=()
  l=$(_xsub_lists); IFS=: read -r -a f <<< "$l"
  (( ${#f[@]} )) && n=$(awk -F'\t' -v t="$1" '$1 == t {print $2; exit}' "${f[@]}" 2>/dev/null)
  echo "${n:-$1}"
}

# Выходы, которых эта сборка Xray не принимает (по тегу в строке).
xray_bad_outbounds() {
  local t probe
  mktmp probe .json || return 1
  while IFS= read -r t; do
    py xray-probe-tag "$XRAY_CONF" "$t" "$probe" && ! xray_test "$probe" >/dev/null && echo "$t"
  done < <(xray_tags)
  return 0
}

xray_fix() {
  local bad=()
  mapfile -t bad < <(xray_bad_outbounds)
  if (( ${#bad[@]} )); then
    py xray-del "$XRAY_CONF" "${bad[@]}"
    _xray_peers_untag "${bad[@]}" >/dev/null
  fi
  _xray_prepare
  if xray_test >/dev/null; then ok "Конфиг принят Xray${bad[*]:+, убраны: ${bad[*]}}"
  else err "Конфиг всё ещё отвергается"; return 1; fi
}

xray_diagnose() {
  local owners why bad=()
  xray_installed || { err "Xray не установлен"; return 1; }
  info "Бинарь: $("$XRAY_BIN" version 2>/dev/null | head -1)"
  if xray_tun_supported; then info "Inbound tun: есть — xray0 поднимает сам Xray"
  else info "Inbound tun: нет — xray0 поднимает tun2socks через $XRAY_SOCKS"; fi
  owners=$(xray_port_owners)
  if (( $(grep -c . <<< "$owners") > 1 )); then
    err "На $XRAY_SOCKS слушают несколько процессов — трафик делится между ними:"
    sed 's/^/      /' <<< "$owners"
  elif [[ -n "$owners" ]]; then
    info "$XRAY_SOCKS слушает: $owners"
  fi
  if why=$(xray_test); then ok "Конфиг принят Xray"; return 0; fi
  err "Конфиг отвергнут:"
  sed 's/^/      /' <<< "$why"
  mapfile -t bad < <(xray_bad_outbounds)
  if (( ${#bad[@]} )); then
    warn "Эта сборка Xray не принимает выходы: ${bad[*]}"
    if (( AUTO_MODE )); then info "Убрать их — «Починить конфиг»"
    elif ask_yes "  Удалить их из конфига? [Y/n]: " y; then xray_fix; fi
  else
    info "Выходы по отдельности принимаются — дело в маршрутизации."
    info "Включение туннеля само чинит ссылки на удалённые выходы."
  fi
}

do_xray_menu() {
  local c
  while true; do
    echo ""
    hdr "Xray"
    xray_status
    echo ""
    echo -e "  ${C}1)${N} Установить / обновить"
    echo -e "  ${C}2)${N} Добавить выход (ссылка)"
    echo -e "  ${C}s)${N} Подписки $(n=$(xray_sub_ids | grep -c .); (( n )) && echo -e "${G}● $n${N}" || echo -e "${D}○ нет${N}")"
    echo -e "  ${C}3)${N} Удалить выход"
    echo -e "  ${C}4)${N} Балансировщик"
    echo -e "  ${C}m)${N} Выход по умолчанию"
    echo -e "  ${C}o)${N} Свой выход клиенту"
    echo -e "  ${C}5)${N} Включить туннель"
    echo -e "  ${C}6)${N} Выключить туннель"
    echo -e "  ${C}7)${N} Перезапустить туннель"
    echo -e "  ${C}8)${N} Клиенты в Xray"
    echo -e "  ${C}9)${N} Диагностика"
    echo -e "  ${C}r)${N} РФ-сайты напрямую $(xray_ru_on && echo -e "${G}● вкл${N}" || echo -e "${D}○ выкл${N}")"
    echo -e "  ${R}d)${N} Удалить Xray"
    echo -e "  ${W}0)${N} ← Назад"
    read_choice c "${C}  Выбор: ${N}" 0 9 0 "r|d|m|o|s"
    case "$c" in
      1) xray_install || true ;;
      2) xray_add_outbound || true ;;
      s) do_xray_subs_menu || true ;;
      3) xray_del_outbound || true ;;
      4) xray_balancer_menu || true ;;
      m) xray_main_menu || true ;;
      o) xray_client_menu || true ;;
      5) xray_up || true ;;
      6) xray_down ;;
      7) xray_restart || true ;;
      8) tunnel_peers_menu "Клиенты в Xray" "$XRAY_PEERS" "$XRAY_IF" "$XRAY_TABLE"; continue ;;
      9) xray_diagnose || true ;;
      r) xray_ru_toggle || true ;;
      d) xray_remove || true ;;
      0) return 0 ;;
    esac
    pause
  done
}
