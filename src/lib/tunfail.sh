# Если туннель упал: на каждый туннель (WARP, Xray, tun2socks, exit-ноды) —
# «напрямую» (как было: клиенты идут с адреса сервера) или «блокировать»
# (клиенты ждут туннель без интернета, кроме «РФ напрямую»). Режим работает в
# rt_up / rt_down (tunnels.sh): у включения и у падения туннеля. Здесь — выбор,
# применение на ходу, сторож и меню.
#
# Сторож (awg2-tunfail.service: при загрузке и по таймеру раз в минуту) стоит,
# пока включён хоть один туннель или выбран режим «блокировать»:
#   - туннель работает — правила клиентов на месте: их снимают перезапуск
#     systemd-networkd (сеть обновилась), «ip rule flush» — и клиенты уходили бы
#     мимо туннеля при «включённом» туннеле;
#   - включён, но лежит, «блокировать» — держит его клиентов: после
#     перезагрузки, пока туннель не поднялся, и если служба туннеля не дошла до
#     своих правил (Xray не дождался выхода). Поднят другой туннель — лежащий не
#     держится: его правила перехватили бы чужих клиентов;
#   - включён, но лежит (Xray, tun2socks) — раз в пять минут пробует вернуть.
#     WARP возвращает свой health-check, exit-ноды — свой сторож.

TUNFAIL_NAMES="warp xray t2s exits"

_tunfail_table() {
  case "$1" in
    warp) echo "$WARP_TABLE" ;; xray) echo "$XRAY_TABLE" ;; t2s) echo "$T2S_TABLE" ;; exits) echo "$EXITS_TABLE" ;;
  esac
}

tunfail_label() {
  case "$1" in warp) echo WARP ;; xray) echo Xray ;; t2s) echo tun2socks ;; exits) echo "Exit-ноды WG" ;; esac
}

_tunfail_log() { mkdir -p "$(dirname "$TUNFAIL_LOG")"; echo "[$(date '+%F %T')] $*" >> "$TUNFAIL_LOG"; }

tunfail_any_block() { grep -q '=block$' "$TUNFAIL_CONF" 2>/dev/null; }
tunfail_block() { [[ "$(rt_fail_mode "$1")" == block ]]; }   # имя

# Таблицы, на которые сейчас есть правила клиентов
_tunfail_rule_tables() { ip rule show 2>/dev/null | awk '$(NF - 1) == "lookup" && $NF ~ /^[0-9]+$/ {print $NF}' | sort -un; }

_tunfail_is_exit_table() { (( $1 == EXITS_TABLE || ($1 >= EXITS_TABLE_BASE && $1 <= EXITS_TABLE_MAX) )); }

# Поднят другой туннель (у него живой маршрут)
_tunfail_other_live() {  # имя
  local t me
  me=$(_tunfail_table "$1")
  for t in $(_tunfail_rule_tables); do
    (( t == me )) && continue
    [[ "$1" == exits ]] && _tunfail_is_exit_table "$t" && continue
    (( t == T2S_TABLE || t == WARP_TABLE || t == XRAY_TABLE )) || _tunfail_is_exit_table "$t" || continue
    rt_table_live "$t" && return 0
  done
  return 1
}

# Кого вести в туннель: строки «адрес|подсеть таблица». У exit-нод клиент
# остаётся в той таблице, где он уже есть (своя нода), новый — в общей.
_tunfail_want() {  # имя
  local name="$1" table net ip t rules
  table=$(_tunfail_table "$name")
  case "$name" in
    warp) rt_rules_want "$WARP_PEERS" "$table" ;;
    xray) rt_rules_want "$XRAY_PEERS" "$table" ;;
    t2s) if [[ -f "$T2S_PEERS" ]]; then rt_rules_want "$T2S_PEERS" "$table"
         else net=$(server_net) && echo "$net $table"; fi ;;
    exits)
      rules=$(ip rule show 2>/dev/null)
      if [[ "$(sed -n 's/^mode=//p' "$EXITS_STATE" 2>/dev/null | head -1)" == peers ]]; then
        rt_rules_want "$EXITS_PEERS" "$table"
      else
        net=$(server_net) && echo "$net $table"
        # Все клиенты AWG — подсетью, клиенты обфускатора — своим списком
        rt_rules_want "$EXITS_PEERS.wgobf" "$table"
      fi | while read -r ip t; do
        [[ "$rules" =~ from\ ${ip//./\\.}\ lookup\ ([0-9]+) ]] && _tunfail_is_exit_table "${BASH_REMATCH[1]}" && t="${BASH_REMATCH[1]}"
        echo "$ip $t"
      done ;;
  esac
}

# Таблицы туннеля: у exit-нод — общая и персональные
_tunfail_tables() {  # имя
  _tunfail_table "$1"
  if [[ "$1" == exits ]]; then seq "$EXITS_TABLE_BASE" "$EXITS_TABLE_MAX"; fi
}

# Правила клиентов туннеля — по списку (RT_ADDED — сколько вернулось)
_tunfail_rules() {  # имя
  local tables=() table
  table=$(_tunfail_table "$1")
  mapfile -t tables < <(_tunfail_tables "$1")
  rt_rules_sync "$table" "${tables[@]}" < <(_tunfail_want "$1") || true
}

# Клиенты туннеля — в его таблицу с «недоступно». 0 — удержание поставлено
# сейчас, 1 — правила уже были (держит сам туннель) или не вышло.
_tunfail_hold() {  # имя
  local table t fresh=1
  table=$(_tunfail_table "$1")
  ip route replace unreachable default metric 4096 table "$table" 2>/dev/null || return 1
  for t in $(_tunfail_rule_tables); do
    [[ "$t" == "$table" ]] || { [[ "$1" == exits ]] && _tunfail_is_exit_table "$t"; } || continue
    fresh=0
    ip route replace unreachable default metric 4096 table "$t" 2>/dev/null || true
  done
  _tunfail_rules "$1"
  (( fresh && RT_ADDED ))
}

# Отпустить клиентов лежащего туннеля (режим «напрямую»): правила и маршруты
# его таблиц сняты — клиенты идут напрямую. Живой туннель — только снять
# «недоступно» под его маршрутом.
_tunfail_release() {  # имя
  local name="$1" t table
  table=$(_tunfail_table "$name")
  for t in "$table" $( [[ "$name" == exits ]] && _tunfail_rule_tables ); do
    [[ "$name" == exits && "$t" != "$table" ]] && ! _tunfail_is_exit_table "$t" && continue
    if rt_table_live "$t"; then
      ip route del unreachable default metric 4096 table "$t" 2>/dev/null || true
    else
      rt_rules_clear "$t"
      ip route flush table "$t" 2>/dev/null || true
    fi
  done
  return 0
}

# Вернуть лежащий Xray или tun2socks: не чаще раза в 5 минут и не в первые
# минуты после загрузки — тогда службы поднимаются сами. Служба маршрутов Xray
# ждёт ответа через выход: пока ждёт — не трогаем.
_tunfail_revive() {  # имя
  local mark="$TUNFAIL_RUN-$1" now last up=0 u units=()
  case "$1" in
    xray) u="$XRAY_ROUTING_UNIT"; units=("$XRAY_UNIT") ;;
    t2s) u="$T2S_UNIT" ;;
    *) return 0 ;;
  esac
  read -r up _ 2>/dev/null < /proc/uptime; up="${up%%.*}"
  [[ "$up" =~ ^[0-9]+$ ]] && (( up < 180 )) && return 0
  [[ "$(systemctl show -p ActiveState --value "$u" 2>/dev/null)" == activating ]] && return 0
  now=$(date +%s); last=$(cat "$mark" 2>/dev/null)
  [[ "$last" =~ ^[0-9]+$ ]] && (( now - last < 300 && now >= last )) && return 0
  echo "$now" > "$mark" 2>/dev/null
  _tunfail_log "$(tunfail_label "$1") включён, но не работает — пробую вернуть"
  if [[ "$1" == xray ]]; then
    # xray0 через tun2socks — отдельная служба: есть, только пока Xray в этом режиме
    grep -qx 'tun_mode=tun2socks' "$XRAY_STATE" 2>/dev/null && units+=("$XRAY_TUN_UNIT")
    systemctl reset-failed "${units[@]}" "$u" 2>/dev/null
    systemctl --no-block start "${units[@]}" 2>/dev/null
  else
    systemctl reset-failed "$u" 2>/dev/null
  fi
  systemctl --no-block restart "$u" 2>/dev/null
  return 0
}

# Проход сторожа. $1 = busy — идёт другая операция с туннелями (включение,
# перезапуск): только удержание, правила и службы — её дело.
tunfail_guard_run() {  # [busy]
  local name table
  for name in $TUNFAIL_NAMES; do
    table=$(_tunfail_table "$name")
    if ! rt_tunnel_on "$table"; then
      # Выключен, а удержание осталось (выключали одновременно с проходом) — отпустить
      [[ "${1:-}" != busy ]] && rt_held "$table" && _tunfail_release "$name"
      continue
    fi
    if rt_table_live "$table"; then
      rt_fail_route "$table"
      # Правила exit-нод держит их сторож: у него и персональные ноды
      [[ "$name" == exits || "${1:-}" == busy ]] && continue
      _tunfail_rules "$name"
      (( RT_ADDED )) && _tunfail_log "$(tunfail_label "$name"): правила клиентов пропали (перезапуск сети?) — возвращено: $RT_ADDED"
      rt_local_rule "$(server_net 2>/dev/null)" "$(sed -n 's/^NET=//p' "$WGOBF_STATE" 2>/dev/null | head -1)"
      continue
    fi
    _tunfail_other_live "$name" && continue
    if [[ "$(rt_fail_mode "$name")" == block ]] && _tunfail_hold "$name"; then
      _tunfail_log "$(tunfail_label "$name") включён, но не работает — клиенты удержаны до его подъёма"
    fi
    [[ "${1:-}" == busy ]] || _tunfail_revive "$name"
  done
  return 0
}

# Точка входа службы: замок операций занят — туннель сейчас включают или
# перезапускают, ждать его незачем: следующий проход через минуту
tunfail_guard_timer() {
  local busy=""
  if [[ -e "$STATE_DIR/api.lock" ]] && exec 8>>"$STATE_DIR/api.lock"; then flock -n 8 || busy=busy; fi
  tunfail_guard_run $busy
}

# Удержан сейчас: включён, не работает, режим «блокировать», правила стоят
tunfail_held() {  # имя
  local table
  table=$(_tunfail_table "$1")
  [[ "$(rt_fail_mode "$1")" == block ]] && rt_tunnel_on "$table" && ! rt_table_live "$table" \
    && grep -qE "lookup $table\$" <<< "$(ip rule show 2>/dev/null)" \
    && grep -q '^unreachable default' <<< "$(ip route show table "$table" 2>/dev/null)"
}

# ── Установка ─────────────────────────────────────────────
_tunfail_emit() {
  emit_script "$TUNFAIL_SCRIPT" 'tunfail_guard_timer' WARP_PEERS XRAY_PEERS T2S_PEERS EXITS_PEERS TUNFAIL_NAMES \
    STATE_DIR TUNFAIL_RUN XRAY_UNIT XRAY_TUN_UNIT XRAY_ROUTING_UNIT \
    "${RT_FUNCS[@]}" _tunfail_table tunfail_label _tunfail_log _tunfail_rule_tables _tunfail_is_exit_table \
    _tunfail_other_live _tunfail_want _tunfail_tables _tunfail_rules _tunfail_hold _tunfail_release _tunfail_revive \
    tunfail_guard_run tunfail_guard_timer || return 1
  # Один юнит: при загрузке (до awg0 — раньше первого клиента: правила и
  # «недоступно» интерфейсов не требуют) и от таймера
  write_unit "$TUNFAIL_UNIT" <<EOF
[Unit]
Description=AWG Toolza — если туннель упал: клиенты туннелей в режиме «блокировать» не уходят напрямую
After=network.target
Before=awg-quick@awg0.service wg-quick@$WGOBF_IF.service

[Service]
Type=oneshot
TimeoutStartSec=60
ExecStart=$TUNFAIL_SCRIPT

[Install]
WantedBy=multi-user.target
EOF
  write_unit "$TUNFAIL_TIMER" <<'EOF'
[Unit]
Description=AWG Toolza — если туннель упал: проверка раз в минуту

[Timer]
OnBootSec=30
OnUnitActiveSec=60
AccuracySec=10

[Install]
WantedBy=timers.target
EOF
}

# Сторож нужен: выбран «блокировать» или включён туннель
_tunfail_need() {
  local n
  tunfail_any_block && return 0
  for n in warp xray exits; do rt_tunnel_on "$(_tunfail_table "$n")" && return 0; done
  unit_file_exists "$T2S_UNIT" && rt_tunnel_on "$T2S_TABLE"
}

# systemd-networkd при своём перезапуске (обновление systemd, netplan apply)
# снимает чужие правила и маршруты — и клиенты уходили бы мимо туннеля, «РФ
# напрямую» и «РФ мимо VPN». Просим не трогать; действует со следующего его старта.
networkd_keep_rules() {
  [[ -f "$NETWORKD_DROPIN" ]] && return 0
  mkdir -p "${NETWORKD_DROPIN%/*}" 2>/dev/null || return 0
  printf '%s\n' "# AWG Toolza: правила и маршруты туннелей клиентов ставит она сама" \
    "[Network]" "ManageForeignRoutingPolicyRules=no" "ManageForeignRoutes=no" | write_file "$NETWORKD_DROPIN" 644 || true
}

_tunfail_units() {
  if _tunfail_need; then
    networkd_keep_rules
    _tunfail_emit || { err "Не удалось записать службу сторожа"; return 1; }
    systemctl enable "$TUNFAIL_UNIT" &>/dev/null || true
    systemctl enable --now "$TUNFAIL_TIMER" &>/dev/null || true
  else
    remove_unit "$TUNFAIL_TIMER" "$TUNFAIL_UNIT"
  fi
  return 0
}

# Режим туннелю (или всем) и сразу — на ходу.
tunfail_set() {  # warp|xray|t2s|exits|all direct|block
  local name="$1" mode="${2:-}" n list
  [[ "$mode" == direct || "$mode" == block ]] || { err "Режим: direct | block"; return 1; }
  if [[ "$name" == all ]]; then list="$TUNFAIL_NAMES"
  elif [[ " $TUNFAIL_NAMES " == *" $name "* ]]; then list="$name"
  else err "Туннель: warp | xray | t2s | exits | all"; return 1; fi
  mkdir -p "$(dirname "$TUNFAIL_CONF")"
  for n in $list; do
    { grep -v "^$n=" "$TUNFAIL_CONF" 2>/dev/null; [[ "$mode" == block ]] && echo "$n=block"; } \
      | write_file "$TUNFAIL_CONF" 644
    # busy — без возврата упавших служб: это дело сторожа
    if [[ "$mode" == block ]]; then tunfail_guard_run busy; else _tunfail_release "$n"; fi
    _tunfail_log "$(tunfail_label "$n"): если упал — $([[ "$mode" == block ]] && echo блокировать || echo напрямую)"
    log_info "если туннель упал: $n → $mode"
  done
  [[ -s "$TUNFAIL_CONF" ]] || rm -f "$TUNFAIL_CONF"
  _tunfail_units || return 1
  if [[ "$mode" == block ]]; then
    ok "$([[ "$name" == all ]] && echo "Все туннели" || tunfail_label "$name"): если упадёт — клиенты ждут его без интернета (кроме «РФ напрямую»)"
  else
    ok "$([[ "$name" == all ]] && echo "Все туннели" || tunfail_label "$name"): если упадёт — клиенты идут напрямую, как раньше"
  fi
}

# Строки статуса: имя, режим, включён, работает, удержан
tunfail_rows() {
  local n table
  for n in $TUNFAIL_NAMES; do
    table=$(_tunfail_table "$n")
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$n" "$(tunfail_label "$n")" "$(rt_fail_mode "$n")" \
      "$(rt_tunnel_on "$table" && echo 1 || echo 0)" "$(rt_table_live "$table" && echo 1 || echo 0)" \
      "$(tunfail_held "$n" && echo 1 || echo 0)"
  done
}

# Таймер сторожа молчит (сброшен, заглох) — вернуть; туннелей больше нет — убрать
tunfail_watchdog() {
  if ! _tunfail_need; then
    unit_file_exists "$TUNFAIL_TIMER" && remove_unit "$TUNFAIL_TIMER" "$TUNFAIL_UNIT"
    return 0
  fi
  systemctl is-active --quiet "$TUNFAIL_TIMER" 2>/dev/null && return 0
  _tunfail_units &>/dev/null || true
}

tunfail_remove() {
  remove_unit "$TUNFAIL_TIMER" "$TUNFAIL_UNIT"
  rm -f "$TUNFAIL_SCRIPT" "$TUNFAIL_CONF" "$TUNFAIL_LOG" "$TUNFAIL_RUN"-* "$NETWORKD_DROPIN"
}

# ── Меню ──────────────────────────────────────────────────
do_tunfail_menu() {
  local c n mode en up st rows=()
  while true; do
    echo ""
    hdr "Если туннель упал"
    echo -e "  ${D}Напрямую — как раньше: клиенты упавшего туннеля идут с адреса сервера."
    echo -e "  Блокировать — ждут туннель без интернета (кроме «РФ напрямую»): адрес сервера"
    echo -e "  не засветится. Выключенный руками туннель клиентов отпускает в любом режиме.${N}"
    echo ""
    mapfile -t rows < <(tunfail_rows)
    for c in "${!rows[@]}"; do
      IFS=$'\t' read -r n _ mode _ _ st <<< "${rows[$c]}"
      echo -e "  ${C}$((c + 1)))${N} $(printf '%-14s' "$(tunfail_label "$n")") $([[ "$mode" == block ]] && echo "${Y}блокировать${N}" || echo "напрямую")$( (( st )) && echo " ${R}— сейчас удерживает клиентов${N}")"
    done
    echo -e "  ${C}a)${N} Всем — напрямую ${D}(как было)${N}"
    echo -e "  ${C}l)${N} Журнал"
    echo -e "  ${W}0)${N} ← Назад"
    read_choice c "${C}  Номер — переключить: ${N}" 0 4 0 "a|l"
    case "$c" in
      0) return 0 ;;
      a) tunfail_set all direct || true ;;
      l) tail -n 40 "$TUNFAIL_LOG" 2>/dev/null || info "Журнал пуст" ;;
      *) IFS=$'\t' read -r n _ mode en up _ <<< "${rows[$((c - 1))]}"
         if [[ "$mode" == block ]]; then tunfail_set "$n" direct || true
         elif (( en && ! up )); then
           # Включён, но лежит: «блокировать» сразу оставит его клиентов без интернета
           warn "$(tunfail_label "$n") сейчас не работает: его клиенты сразу останутся без интернета (кроме «РФ напрямую»)"
           if ask_yes "  Блокировать? [y/N]: " n; then tunfail_set "$n" block || true; fi
         else tunfail_set "$n" block || true; fi ;;
    esac
    pause
  done
}
