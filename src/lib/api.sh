# Машинный интерфейс для Telegram-бота: awg2 api КОМАНДА [аргументы].
#
# Каждый вызов печатает одну строку JSON:
#   {"ok": true, "rc": 0, "data": ..., "log": "вывод без цвета", "error": ""}
# data — результат для кнопок и списков, log — тот же текст, что видит
# пользователь меню, error — последняя строка «×» при неудаче.
# Бот вызывает те же функции-ядра, что и меню: поведение у них одно.
#
# Большие входные данные (конфиг exit-ноды, профиль WARP) идут через stdin.
# Долгое (сборка модуля, установка, обновление) запускается задачей:
#   awg2 api job start КОМАНДА...      → data.id
#   awg2 api job status ID [СМЕЩЕНИЕ]  → состояние, новый кусок журнала, итог
# Задача живёт в своём юните systemd и переживает перезапуск бота — поэтому
# через неё бот может обновить, перезапустить и удалить самого себя.
#
# Изменяющие команды выполняются по одной (flock); чтение — без очереди.

API_VERSION=1
API_MODE=0          # 1 — вызов пришёл из awg2 api (например, от бота)
API_JOBS="" API_LOCK="" API_LOG="" API_DATA="" API_IN="" API_RESULT="" API_SELF=""
API_STDIN_READ=0
API_ARGS=()

# ── JSON ──────────────────────────────────────────────────
# Строка для py json-kv: «ключ[:тип]<TAB>значение». Типы: n число, b да/нет,
# j готовый JSON, f содержимое файла; без типа — строка; списки — _kvl, _kvr.
_kv() { printf '%s\t%s\n' "$1" "${2//[$'\n\r']/ }"; }
# Список и таблица из stdin — одной строкой для json-kv (элементы через \x1f):
# JSON соберёт тот же Python, что и ответ. Через «:j "$(… | py json-list)"»
# каждый список стоил отдельного запуска Python — на слабом VPS ~0,1 с
_kvl() {  # ключ < строки → список непустых строк
  local kv_lines=() IFS=$'\x1f'
  mapfile -t kv_lines
  kv_lines=("${kv_lines[@]//[$'\r\x1f']/}")
  printf '%s:L\t%s\n' "$1" "${kv_lines[*]}"
}
_kvr() {  # ключ колонка[:тип]... < строки TSV → список объектов (как py json-rows)
  local k="$1" c kv_lines=() IFS=,
  shift; c="$*"
  mapfile -t kv_lines
  kv_lines=("${kv_lines[@]//[$'\r\x1f']/}")
  IFS=$'\x1f'
  printf '%s:R=%s\t%s\n' "$k" "$c" "${kv_lines[*]}"
}
_b() { if "$@" &>/dev/null; then echo 1; else echo 0; fi; }
# Счётчик из файла или вывода команды: не число (нет интерфейса) — 0
_n() { local v; v=$("$@" 2>/dev/null | head -1); [[ "$v" =~ ^[0-9]+$ ]] && echo "$v" || echo 0; }
# Данные команды — строки как есть, с заголовком «#awg2-defer»: JSON из них
# соберёт ответ (py api-envelope) тем же запуском Python. Отдельный Python на
# данные стоил на слабом VPS ~0,1 с на команду, в пакете — на каждую
_api_defer() {  # преобразователь [аргументы] < строки → $API_DATA
  local IFS=$'\t' l
  {
    printf '#awg2-defer\t%s\n' "$*"
    while IFS= read -r l || [[ -n "$l" ]]; do printf '%s\n' "$l"; done
  } > "$API_DATA"
}
api_obj() { _api_defer json-kv; }
api_rows() { _api_defer json-rows "$@"; }
api_list() { _api_defer json-list; }

_api_usage() { err "Использование: awg2 api $*"; return 2; }

# stdin читается только командами, которым он нужен: иначе вызов из
# скрипта с открытым, но пустым stdin ждал бы его конца вечно.
_api_wants_stdin() {
  case "$1 ${2:-}" in
    "exits add"|"warp import") return 0 ;;
    # Пароль бэкапа — только когда его явно передают словом «pass»
    "backup inspect"|"backup restore") [[ " ${*:3} " == *" pass "* ]] ;;
    "backup key") [[ "${3:-}" == set ]] ;;
    # Адрес подписки — секрет: через stdin, не в аргументах (их видно в ps);
    # свои заголовки подписки — тоже
    # С номером подписки (xray sub 2 set) — те же слова на одно дальше
    "xray sub") local w=("${@:3}"); [[ "${w[0]:-}" =~ ^[1-9]$ ]] && w=("${w[@]:1}")
                [[ "${w[0]:-}" == set || "${w[0]:-}" == skip || "${w[0]:-} ${w[1]:-}" == "app custom" ]] ;;
    # Секреты «-»: значение — первой строкой stdin (_api_secret)
    "warp license"|"xray add"|"t2s up") [[ "${3:-}" == - ]] ;;
    "bot proxy") [[ "${3:-} ${4:-}" == "set -" ]] ;;
    *) return 1 ;;
  esac
}
_api_stdin() {
  (( API_STDIN_READ )) && return 0
  API_STDIN_READ=1
  [[ -t 4 ]] || cat <&4 > "$API_IN"
}
# Секрет команды → REPLY: аргументом (как раньше) или, если он «-», — первой
# строкой stdin: аргументы видны всем в списке процессов, пока awg2 работает
_api_secret() {
  REPLY="${1:-}"
  [[ "$REPLY" == - ]] || return 0
  REPLY=""
  _api_stdin
  IFS= read -r REPLY < "$API_IN" || true
  REPLY="${REPLY%$'\r'}"
}

# «up» — работает, «off» — настроен и выключен, «none» — не настроен.
_api_tun() {
  local check="$1" f
  shift
  "$check" &>/dev/null && { echo up; return; }
  for f in "$@"; do [[ -e "$f" ]] && { echo off; return; }; done
  echo none
}

# Срок клиента: unix-время, +30d / +12h / +45m или дата для date -d.
# Значение приходит от бота и панели: в арифметику bash попадают только
# цифры, проверенные регуляркой, — bash вычисляет содержимое переменной как
# выражение, и непроверенная строка могла бы выполнить команду.
_api_ts() {
  local v="$1" n re_date='^[0-9A-Za-z :./+-]{1,40}$'
  if [[ "$v" =~ ^\+([0-9]{1,6})([dhm])$ ]]; then
    n=$((10#${BASH_REMATCH[1]}))
    case "${BASH_REMATCH[2]}" in d) n=$((n * 86400)) ;; h) n=$((n * 3600)) ;; m) n=$((n * 60)) ;; esac
    echo $(( $(date +%s) + n ))
  elif [[ "$v" =~ ^[0-9]{1,12}$ ]]; then
    echo $((10#$v))
  elif [[ "$v" =~ $re_date ]]; then
    date -d "$v" +%s 2>/dev/null
  fi
  return 0
}

# ── Сводка ────────────────────────────────────────────────
_api_status() {
  local n=0
  _api_ro_prefetch units markers
  os_detect
  # Адрес сервера — здесь, в этой оболочке: внутри $(…) ниже кэш public_ip_cached
  # не сохраняется, и без этого адрес узнавался дважды (ip и endpoint)
  public_ip_cached >/dev/null
  update_check_async || true
  upstream_refresh_async || true
  country_refresh_async || true
  # Число клиентов — по секциям [Peer], без разбора конфига Python'ом
  server_exists && n=$(grep -ciE '^[[:space:]]*\[[[:space:]]*peer[[:space:]]*\][[:space:]]*(#.*)?$' "$SERVER_CONF" || true)
  {
    _kv version "$VERSION_SHOW"; _kv api:n "$API_VERSION"
    _kv channel "$UPDATE_CHANNEL"; _kv update "$(update_available || true)"
    _kv host "$(hostname)"; _kv ip "$(public_ip_cached)"; _kv country "$(server_country)"
    _kv country_auto "$(country_auto)"; _kv country_manual:b "$(_b country_is_manual)"; _kv country_votes "$(country_votes)"
    _kv uptime:n "$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 0)"
    _kv os "$OS_LABEL"; _kv kernel "$(uname -r)"
    _kv components.installed:b "$(_b command -v awg)"
    _kv components.module "$(mod_tag)"; _kv components.tools "$(tools_tag)"
    _kv components.loaded:b "$(_b mod_loaded)"
    _kv components.module_update "$(mod_update_available)"
    _kv components.tools_update "$(tools_update_available)"
    _kv components.reboot "$(reboot_reason)"
    _kv components.kernel_gap "$(kernel_gap_line)"
    _kv components.kernel_new "$(kernel_ready_new)"
    _kv components.kernel_auto:b "$(_b kfix_on)"
    _kv components.kernel_fix "$(kfix_failed && echo fail)"
    _kv components.kernel_fix_why "$(kfix_failed && _kfix_get WHY)"
    _kv server.exists:b "$(_b server_exists)"
    if server_exists; then
      _kv server.up:b "$(_b iface_up)"
      _kv server.proto "$(server_proto)"; _kv server.profile "$(server_profile)"
      _kv server.profile_label "$(profile_label)"
      _kv server.port:n "$(server_port)"; _kv server.net "$(server_net)"
      _kv server.endpoint "$(endpoint_host):$(server_port)"; _kv server.domain "$(endpoint_domain)"
      _kv server.region "$(server_region)"; _kv server.mtu:n "$(conf_iface_get MTU)"
      _kv server.mimicry "$(conf_marker AWG_MIMICRY)"; _kv server.clients:n "$n"
      # Онлайн — рукопожатие за последние 3 минуты
      _kv server.online:n "$(awg show "$AWG_IF" latest-handshakes 2>/dev/null \
        | awk -v now="$(date +%s)" '$2 > 0 && now - $2 < 180' | wc -l)"
    fi
    _kv tunnels.warp "$(_api_tun warp_is_up "$WARP_CONF" "$USQUE_CONF")"
    _kv tunnels.warp_failed:b "$(_b warp_failed)"
    _kv tunnels.warp_block:b "$(_b tunfail_block warp)"
    _kv tunnels.xray "$(_api_tun xray_is_up "$XRAY_CONF")"
    # Для оповещений бота: Xray включён, а не работает (down|notraffic)
    if [[ -f "$XRAY_STATE" ]]; then
      _kv tunnels.xray_fail "$(xray_fail)"; _kv tunnels.xray_why "$(xray_fail_why)"; _kv tunnels.xray_block:b "$(_b tunfail_block xray)"
    fi
    _kv tunnels.tun2socks "$(_api_tun t2s_is_up "$T2S_CONF")"
    _kv tunnels.exits "$(_api_tun exits_is_up "$EXITS_DIR"/awg-exit-*.conf)"
    # Для оповещений бота: упавшие ноды «имя:причина,…», общий выход сейчас
    if exits_is_up; then
      _kv tunnels.exits_dead "$(exits_dead_list)"; _kv tunnels.exits_active "$(exits_shared_now)"
      _kv tunnels.exits_block:b "$(_b tunfail_block exits)"
    fi
    _kv tunnels.cascade:n "$(cascade_count)"
    if dns_installed; then _kv tunnels.dns "$(dns_running && echo up || echo off)"
    else _kv tunnels.dns none; fi
    if wgobf_installed; then _kv wgobf "$(wgobf_running && echo up || echo off)"; else _kv wgobf none; fi
    _kv bot.installed:b "$(_b bot_installed)"; _kv bot.active:b "$(_b unit_active "$BOT_UNIT")"
    _kv bot.version "$(bot_version)"
  } | api_obj
}

# ── Сервер ────────────────────────────────────────────────
_api_server() {
  local a="${1:-}" rc=0
  shift || true
  case "$a" in
    info)
      _api_ro_prefetch markers
      # Поддержка 3.1 — из кэша (модуль, tools и сборка в памяти не менялись):
      # server info зовут почти все экраны бота и панели, а проба на сервере
      # 2.0 — это пробный интерфейс на каждый вызов. Сервера ещё нет — мастеру
      # нужен тот же честный ответ, что и меню.
      proto31_cached || rc=$?
      {
        _kv installed:b "$(_b command -v awg)"; _kv exists:b "$(_b server_exists)"
        _kv proto31:b "$([[ $rc == 0 ]] && echo 1 || echo 0)"
        # Почему нет 3.1: components | tools | module | check (не прошла проба)
        _kv proto31_why "$([[ $rc == 0 ]] || proto_why 3.1)"
        _kv reboot "$(reboot_reason)"
        # Глобальный IPv6 сервера — для входа клиентов по IPv6 (пусто — нет)
        _kv ipv6 "$(public_ip6)"
        if server_exists; then
          _kv up:b "$(_b iface_up)"; _kv proto "$(server_proto)"
          _kv profile "$(server_profile)"; _kv profile_label "$(profile_label)"
          _kv port:n "$(server_port)"; _kv net "$(server_net)"; _kv mtu:n "$(conf_iface_get MTU)"
          _kv endpoint "$(endpoint_host):$(server_port)"; _kv domain "$(endpoint_domain)"
          _kv region "$(server_region)"; _kv mimicry "$(conf_marker AWG_MIMICRY)"
          _kv mimicry_domain "$(conf_marker AWG_MIMICRY_DOMAIN)"; _kv obf_level "$(conf_marker AWG_OBF_LEVEL)"
          _kv clients:n "$(client_files | grep -c . || true)"
        fi
      } | api_obj
      return 0 ;;
    install) do_install ;;
    create)
      server_create_opts "$@" || return 1
      { _kv client "$S_FIRST_CLIENT"; _kv file "$(client_file "$S_FIRST_CLIENT")"; } | api_obj ;;
    restart) do_restart ;;
    params)
      server_exists || { err "Сервер не создан"; return 1; }
      local sub="${1:-}" k v
      shift || true
      case "$sub" in
        ""|check)
          params_check "$@" || return 1
          {
            _kv proto "$(server_proto)"; _kv mtu:n "$(conf_iface_get MTU)"
            _kv clients:n "$(client_files | grep -c . || true)"
            while IFS=$'\t' read -r k v; do _kv "values.$k" "$v"; done <<< "$PARAMS_KEYS"
            _kvl errors <<< "$PARAMS_ERR"; _kvl warnings <<< "$PARAMS_WARN"
            _kvl changed <<< "$PARAMS_CHANGED"; _kvl breaking <<< "$PARAMS_BREAKING"
          } | api_obj ;;
        gen)
          [[ "${1:-pro}" =~ ^(lite|pro)$ ]] || { _api_usage "server params gen [lite|pro]"; return; }
          params_gen "${1:-pro}" || return 1
          { _kv proto "$(server_proto)"
            while IFS=$'\t' read -r k v; do [[ -n "$k" ]] && _kv "values.$k" "$v"; done <<< "$PARAMS_GEN"; } | api_obj ;;
        set)
          server_params_set "$@" || return 1
          { _kvl changed <<< "$PARAMS_CHANGED"; _kvl breaking <<< "$PARAMS_BREAKING"
            _kv clients:n "$PARAMS_CLIENTS"; } | api_obj ;;
        *) _api_usage "server params [check|gen [lite|pro]|set [force]] [Ключ=значение...]" ;;
      esac ;;
    proto)
      [[ "${1:-}" =~ ^(2\.0|3\.1)$ ]] || { _api_usage "server proto 2.0|3.1"; return; }
      server_exists || { err "Сервер не создан"; return 1; }
      server_regen_params "$1" ;;
    repair)
      do_repair; rc=$?
      { _kv issues:n "$REPAIR_ISSUES"; _kv fixed:n "$REPAIR_FIXED"; } | api_obj
      return "$rc" ;;
    endpoint)
      [[ -n "${1:-}" ]] || { _api_usage "server endpoint ДОМЕН|ip [keep]"; return; }
      endpoint_set "$([[ "$1" == ip ]] || echo "$1")" "$([[ "${2:-}" == keep ]] && echo 0 || echo 1)" ;;
    reset) server_reset ;;
    reboot) server_reboot ;;
    *) _api_usage "server info|install|create [ключ=значение...]|restart|params [check|set [force]] [Ключ=значение...]|proto 2.0|3.1|repair|endpoint ДОМЕН|ip [keep]|reset|reboot" ;;
  esac
}

# ── Модуль ядра и amneziawg-tools ─────────────────────────
_api_module() {
  local a="${1:-}" f
  shift || true
  case "$a" in
    report)
      {
        _kv kernel "$(uname -r)"; installed_kernels | _kvl kernels
        _kv module "$(mod_tag)"; _kv tools "$(tools_tag)"; _kv loaded:b "$(_b mod_loaded)"
        _kv module_update "$(mod_update_available)"; _kv tools_update "$(tools_update_available)"
        _kv module_latest "$(upstream_latest mod)"; _kv tools_latest "$(upstream_latest tools)"
        _kv reboot "$(reboot_reason)"; _kv secure_boot:b "$(_b secure_boot_on)"
        _kv kernel_gap "$(kernel_gap_line)"
        _kv kernel_new "$(kernel_ready_new)"; _kv kernel_auto:b "$(_b kfix_on)"
        _kv kernel_fix "$(kfix_failed && echo fail)"; _kv kernel_fix_why "$(kfix_failed && _kfix_get WHY)"
        _kv backups:n "$(mod_backups | grep -c . || true)"
      } | api_obj
      components_report ;;
    check)
      upstream_refresh || { err "Нет доступа к github.com — версии не проверены"; return 1; }
      { _kv module "$(upstream_latest mod)"; _kv tools "$(upstream_latest tools)"
        _kv module_update "$(mod_update_available)"; _kv tools_update "$(tools_update_available)"; } | api_obj
      ok "Модуль: $(upstream_latest mod), tools: $(upstream_latest tools)" ;;
    tags)
      upstream_tags "$MOD_REPO" | head -15 | api_list
      # Пустой список — только заголовок данных
      (( $(grep -c . "$API_DATA") > 1 )) || { err "Список тегов не получен (нет доступа к github.com)"; return 1; } ;;
    update)
      local tag="" force=""
      for f in "$@"; do if [[ "$f" == force ]]; then force=force; else tag="$f"; fi; done
      [[ -z "$tag" || "$tag" =~ ^v?[0-9][0-9A-Za-z._-]*$ ]] || { err "Тег вида v3.1.20260906"; return 1; }
      mod_update_flow "$tag" "$force" ;;
    tools) tools_update_flow "${1:-}" ;;
    all) components_update_flow ;;
    reload) mod_reload ;;
    rebuild) mod_rebuild_all ;;
    # Таймер: ядро без модуля — заголовки и сборка (force — без паузы после неудачи)
    autofix) mod_autofix "${1:-}" ;;
    backups)
      while IFS= read -r f; do printf '%s\t%s\t%s\n' "$f" "${f##*/}" "$(stat -c %Y "$f")"; done < <(mod_backups) \
        | api_rows path name time:n ;;
    rollback)
      [[ -n "${1:-}" ]] || { _api_usage "module rollback ФАЙЛ"; return; }
      mod_rollback "$1" ;;
    *) _api_usage "module report|check|tags|update [ТЕГ] [force]|tools [force]|all|reload|rebuild|autofix [force]|backups|rollback ФАЙЛ" ;;
  esac
}

# ── Клиенты ───────────────────────────────────────────────
_api_clients() {
  local a="${1:-}" dump
  shift || true
  case "$a" in
    list|"")
      server_exists || { echo '[]' > "$API_DATA"; return 0; }
      mktmp dump || return 1
      awg show "$AWG_IF" dump > "$dump" 2>/dev/null || true
      py clients-json "$SERVER_CONF" "$dump" "$CLIENT_DIR" "$WARP_PEERS" "$XRAY_PEERS" "$EXITS_PEERS" "$TRAFFIC_DB" "$T2S_PEERS" > "$API_DATA" ;;
    bulk) _api_clients_bulk "$@" ;;
    del) _api_clients_del "$@" ;;
    export)
      clients_export || return 1
      { _kv file "$EXPORT_PATH"; } | api_obj ;;
    purge-blocked) clients_purge_blocked ;;
    clean) clients_clean ;;
    *) _api_usage "clients list|bulk ИМЕНА|ПРЕФИКС:ЧИСЛО [ключ=значение...]|del ИМЯ,ИМЯ...|export|purge-blocked|clean" ;;
  esac
}

# clients del a,b,c — как «Удалить → Несколько по именам» в меню: копия
# awg0.conf рядом, затем по одному. data — список удалённых.
_api_clients_del() {
  local n pub names=() gone=() parts=() outs XRAY_OUTS_DEFER=1
  [[ -n "${1:-}" ]] || { _api_usage "clients del ИМЯ,ИМЯ..."; return; }
  server_exists || { err "Сервер не создан"; return 1; }
  IFS=',' read -r -a parts <<< "$1"
  for n in "${parts[@]}"; do
    n="${n// /}"
    [[ -n "$n" ]] && names+=("$n")
  done
  conf_keep_copy pre_delete
  outs=$(_xray_outs)
  for n in "${names[@]}"; do
    pub=$(client_pub "$n")
    if [[ -z "$pub" ]]; then warn "Нет клиента: $n"; continue; fi
    client_delete "$pub" && gone+=("$n")
  done
  _xray_outs_apply "$outs" || true
  printf '%s\n' "${gone[@]}" | api_list
  (( ${#gone[@]} )) || { err "Никого не удалил"; return 1; }
}

# Разбор «expire= mimicry= dns= mtu=» → переменные _O_*.
_O_EXPIRE="" _O_MIM="" _O_DNS="" _O_MTU=""
_api_client_opts() {
  local kv v
  _O_EXPIRE="" _O_MIM=server _O_DNS="1.1.1.1, 1.0.0.1" _O_MTU="" _O_ENTRY=""
  for kv in "$@"; do
    v="${kv#*=}"
    case "${kv%%=*}" in
      expire) if [[ -n "$v" ]]; then
                _O_EXPIRE=$(_api_ts "$v")
                [[ "$_O_EXPIRE" =~ ^[0-9]+$ ]] || { err "Срок не распознан: $v"; return 1; }
                (( _O_EXPIRE > $(date +%s) + 60 )) || { err "Срок уже прошёл: $v"; return 1; }
              fi ;;
      mimicry) _O_MIM="$v" ;;
      dns) valid_dns_list "$v" || { err "dns: IPv4 через запятую"; return 1; }; _O_DNS="$v" ;;
      mtu) [[ "$v" =~ ^[0-9]+$ ]] && (( v >= 1280 && v <= 1500 )) || { err "mtu: 1280-1500"; return 1; }
           _O_MTU="$v" ;;
      entry) [[ "$v" == direct || -n "$(py entry "$SERVER_CONF" get "$v" 2>/dev/null)" ]] \
               || { err "Точки входа «$v» нет"; return 1; }
             _O_ENTRY="$v" ;;
      *) err "Неизвестный параметр: ${kv%%=*}"; return 1 ;;
    esac
  done
}

# clients bulk a,b,c | префикс:число [опции] — мимикрия генерируется один раз.
_api_clients_bulk() {
  local spec="${1:-}" names=() parts=() n i prefix count part addr created=()
  [[ -n "$spec" ]] || { _api_usage "clients bulk ИМЯ,ИМЯ... | ПРЕФИКС:ЧИСЛО [expire=] [mimicry=] [dns=] [mtu=] [entry=]"; return; }
  shift
  server_exists || { err "Сервер не создан"; return 1; }
  _api_client_opts "$@" || return 1
  if [[ "$spec" =~ ^([A-Za-z0-9_-]{1,27}):([0-9]+)$ ]]; then
    prefix="${BASH_REMATCH[1]}"; count="${BASH_REMATCH[2]}"
    (( count >= 1 && count <= 200 )) || { err "Число клиентов: 1-200"; return 1; }
    i=1
    while (( ${#names[@]} < count && i < 10000 )); do
      printf -v n '%s-%03d' "$prefix" "$i"
      _name_free "$n" && names+=("$n")
      i=$((i + 1))
    done
  else
    IFS=',' read -r -a parts <<< "$spec"
    for part in "${parts[@]}"; do
      n="${part//[[:space:]]/}"
      [[ -n "$n" ]] || continue
      if [[ " ${names[*]} " == *" $n "* ]] || ! _name_free "$n"; then warn "Пропущено: $n (занято или недопустимо)"; continue; fi
      names+=("$n")
    done
  fi
  (( ${#names[@]} )) || { err "Нет имён для создания"; return 1; }
  [[ -n "$_O_MTU" ]] || _O_MTU=$(conf_iface_get MTU)
  mimicry_from_spec "$_O_MIM" || return 1
  for n in "${names[@]}"; do
    addr=$(free_client_ip) || { warn "Подсеть заполнена — стоп"; break; }
    client_add "$n" "$addr" "$_O_DNS" "$_O_MTU" "$_O_EXPIRE" || { warn "$n: не создан"; continue; }
    ok "$n → $CLIENT_ADDR"
    created+=("$n")
  done
  printf '%s\n' "${created[@]}" | api_list
  (( ${#created[@]} )) || { err "Ни один клиент не создан"; return 1; }
  success_box "Создано клиентов: ${#created[@]} из ${#names[@]}"
}

_api_client() {
  local a="${1:-}" name="${2:-}" f
  [[ -n "$name" ]] || { _api_usage "client add|del|rename|conf|mimicry|expire|unexpire|limit|limit-reset|limit-mode|speed|reissue|entry ИМЯ ..."; return; }
  shift 2
  case "$a" in
    add)
      _api_client_opts "$@" || return 1
      client_create "$name" "$_O_EXPIRE" "$_O_MIM" "$_O_DNS" "$_O_MTU" || return 1
      f=$(client_file "$name")
      { _kv name "$name"; _kv file "$f"; _kv text:f "$f"; } | api_obj ;;
    del) client_remove "$name" ;;
    rename)
      [[ -n "${1:-}" ]] || { _api_usage "client rename СТАРОЕ НОВОЕ"; return; }
      client_rename "$name" "$1" ;;
    conf)
      f=$(client_file "$name")
      [[ -f "$f" ]] || { client_no_conf "$name"; return 1; }
      { _kv name "$name"; _kv file "$f"; _kv size:n "$(stat -c %s "$f")"; _kv text:f "$f"; } | api_obj ;;
    mimicry)
      [[ -n "${1:-}" ]] || { _api_usage "client mimicry ИМЯ none|server|профиль[:уровень[:домен[:бюджет]]]"; return; }
      client_set_mimicry "$name" "$1" || return 1
      f=$(client_file "$name")
      { _kv name "$name"; _kv file "$f"; _kv mimicry "$(mimicry_tag)"; _kv packets:n "${#I_LINES[@]}"
        _kv text:f "$f"; } | api_obj ;;
    expire)
      [[ -n "${1:-}" ]] || { _api_usage "client expire ИМЯ unix-время|+30d|+12h|дата"; return; }
      client_expire_set "$name" "$(_api_ts "$1")" ;;
    unexpire) client_expire_clear "$name" ;;
    entry)
      [[ -n "${1:-}" ]] || { _api_usage "client entry ИМЯ ВХОД|direct"; return; }
      client_entry_set "$name" "$1" || return 1
      f=$(client_file "$name")
      { _kv name "$name"; _kv endpoint "$(client_endpoint "$name")"; _kv file "$f"
        [[ -f "$f" ]] && _kv text:f "$f"; } | api_obj ;;
    limit)
      [[ -n "${1:-}" ]] || { _api_usage "client limit ИМЯ 50G|500M|off [month|total]"; return; }
      client_limit_set "$name" "$1" "${2:-month}" ;;
    limit-reset) client_limit_reset "$name" ;;
    limit-mode)
      [[ -n "${1:-}" ]] || { _api_usage "client limit-mode ИМЯ block|Мбит/с"; return; }
      client_limit_mode "$name" "$1" ;;
    speed)
      [[ -n "${1:-}" ]] || { _api_usage "client speed ИМЯ Мбит/с|off"; return; }
      client_speed_set "$name" "$1" ;;
    reissue)
      client_reissue "$name" || return 1
      f=$(client_file "$name")
      { _kv name "$name"; _kv file "$f"; _kv text:f "$f"; } | api_obj ;;
    *) _api_usage "client add|del|rename|conf|mimicry|expire|unexpire|limit|limit-reset|limit-mode|speed|reissue|entry ИМЯ ..." ;;
  esac
}

# chain — сколько пакетов войдёт в цепочку: крупный QUIC под предел длины
# I1-I5 влезает один, и «цепочка» из него — тот же I1.
_api_mimicry() {
  local i id label hint
  for i in "${MIMICRY_INFO[@]}"; do
    IFS='|' read -r id label hint <<< "$i"
    printf '%s\t%s\t%s\t%s\t%s\n' "$id" "$label" "$hint" "$(_profile_needs_domain "$id" && echo 1 || echo 0)" \
      "$(_cps_fit "$(cps_default_budget "$id")" "$(_cps_pkt_len "$id")")"
  done | api_rows id label hint domain:b chain:n
}

# ── Трафик по дням ────────────────────────────────────────
_api_traffic() {
  local tr wtr name="" days=30
  case "${1:-}" in
    daily)
      # Два аргумента — всегда «ИМЯ|all ДНЕЙ»: имя клиента может быть числом
      if (( $# >= 3 )); then name="$2"; [[ "$3" =~ ^[0-9]+$ ]] && days="$3"
      elif [[ "${2:-}" =~ ^[0-9]+$ ]]; then days="$2"
      else name="${2:-}"; fi
      [[ "$name" == all ]] && name=""
      server_exists || { err "Сервер не создан"; return 1; }
      mktmp tr || return 1
      awg show "$AWG_IF" transfer > "$tr" 2>/dev/null || true
      py traffic-daily "$SERVER_CONF" "$TRAFFIC_DB" "$tr" "$name" "$days" > "$API_DATA" ;;
    now)
      # Счётчики прямо сейчас — панель считает по ним живую скорость:
      # клиенты awg0 и отдельно клиенты WG + обфускатора (wgobf0)
      server_exists || { err "Сервер не создан"; return 1; }
      mktmp tr || return 1
      mktmp wtr || return 1
      awg show "$AWG_IF" transfer > "$tr" 2>/dev/null || true
      if wgobf_installed; then wg show "$WGOBF_IF" transfer > "$wtr" 2>/dev/null || true; fi
      py traffic-now "$SERVER_CONF" "$tr" "$WGOBF_WG_CONF" "$wtr" > "$API_DATA" ;;
    *) _api_usage "traffic daily [ИМЯ|all] [ДНЕЙ] | now" ;;
  esac
}

# ── Диагностика ───────────────────────────────────────────
_api_diag() {
  case "${1:-}" in
    status) _api_ro_prefetch units markers; do_status ;;
    domains) domains_check "$([[ "${2:-}" == ru ]] && echo ru || echo world)" ;;
    sniff-list) _sniff_candidates | api_rows name endpoint ;;
    sniff)
      [[ -n "${2:-}" ]] || { _api_usage "diag sniff ИМЯ"; return; }
      sniff_client "$2" ;;
    dpi-hint) do_client_dpi_hint ;;
    route)
      [[ -n "${3:-}" ]] || { _api_usage "diag route КЛИЕНТ АДРЕС"; return; }
      local rows
      # err пишет в stdout: при отказе он в rows — вернуть его в журнал
      if ! rows=$(diag_route "$2" "$3"); then printf '%s\n' "$rows"; return 1; fi
      { _kv client "$2"; _kv input "$3"
        _kv ip "$(clients_name_ip | awk -F'|' -v n="$2" '$1 == (n "") {print $2; exit}')"
        printf '%s\n' "$rows" | _kvr rows ip kind dev note; } | api_obj ;;
    *) _api_usage "diag status|domains world|ru|sniff-list|sniff ИМЯ|dpi-hint|route КЛИЕНТ АДРЕС" ;;
  esac
}

# ── Бэкапы ────────────────────────────────────────────────
_api_backup() {
  local a="${1:-}" p
  shift || true
  case "$a" in
    create)
      backup_create archive "${1:-}" "${2:-}" || return 1
      { _kv path "$BACKUP_PATH"; _kv size:n "$(stat -c %s "$BACKUP_PATH")"; } | api_obj ;;
    list)
      while IFS= read -r p; do
        printf '%s\t%s\t%s\t%s\t%s\n' "$p" "${p##*/}" "$([[ -d "$p" ]] && echo 1 || echo 0)" \
          "$(stat -c %Y "$p")" "$(du -sb "$p" 2>/dev/null | cut -f1)"
      done < <(_restore_list) | api_rows path name full:b time:n size:n ;;
    inspect)
      [[ -n "${1:-}" ]] || { _api_usage "backup inspect ПУТЬ [pass] (pass — пароль в stdin)"; return; }
      _api_backup_pass "$@"
      _restore_prepare "$1" || return $?
      { _kv encrypted:b "$(_b backup_encrypted "$1")"
        _kv clients:n "$(find "$RESTORE_SRC" -maxdepth 1 -name '*_awg[23].conf' | grep -c . || true)"
        _kv wgobf:b "$(_b test -d "$RESTORE_SRC/wgobf/etc")"
        _kv tunnels:b "$(_b test -f "$RESTORE_SRC/tunnels.tar.gz")"
        _kv warp:b "$(_b test -d "$RESTORE_SRC/warp")"
        _kv meta:f "$RESTORE_SRC/backup_meta.txt"; } | api_obj ;;
    restore)
      [[ -n "${1:-}" ]] || { _api_usage "backup restore ПУТЬ [wgobf] [tunnels] [pass] (pass — пароль в stdin)"; return; }
      _api_backup_pass "$@"
      backup_restore "$@" ;;
    pack)
      [[ -n "${1:-}" ]] || { _api_usage "backup pack ПУТЬ"; return; }
      backup_pack "$1" || return 1
      { _kv path "$PACK_PATH"; _kv name "${PACK_PATH##*/}"; _kv size:n "$(stat -c %s "$PACK_PATH")"
        _kv encrypted:b "$PACK_ENC"; } | api_obj ;;
    key)
      case "${1:-}" in
        ""|status) { _kv set:b "$(_b backup_key_on)"; _kv iter:n "$BACKUP_ENC_ITER"; } | api_obj ;;
        set) _api_stdin; backup_key_set < "$API_IN" ;;
        clear) backup_key_clear ;;
        *) _api_usage "backup key [status]|set (пароль — stdin)|clear" ;;
      esac ;;
    *) _api_usage "backup create [auto [ХРАНИТЬ]]|list|inspect ПУТЬ [pass]|restore ПУТЬ [wgobf] [tunnels] [pass]|pack ПУТЬ|key [status|set|clear]" ;;
  esac
}

# Пароль к зашифрованному бэкапу — первой строкой stdin, если среди слов
# команды есть «pass» (без него stdin не читается: вызов из скрипта с
# открытым stdin ждал бы его конца)
_api_backup_pass() {  # слова команды
  [[ " ${*:2} " == *" pass "* ]] || return 0
  _api_stdin
  [[ -s "$API_IN" ]] && RESTORE_PASS="$API_IN"
  return 0
}

# ── Туннели ───────────────────────────────────────────────
_api_tunnels() {
  local file name ip on
  case "${1:-}" in
    status|"")
      _api_ro_prefetch units
      { _kv warp "$(_api_tun warp_is_up "$WARP_CONF" "$USQUE_CONF")"
        _kv xray "$(_api_tun xray_is_up "$XRAY_CONF")"
        # Включён, но лежит: переключатель не «выключен» — его ещё надо уметь выключить
        _kv warp_failed:b "$(_b warp_failed)"; _kv xray_failed:b "$(_b xray_failed)"
        _kv tun2socks "$(_api_tun t2s_is_up "$T2S_CONF")"
        _kv exits "$(_api_tun exits_is_up "$EXITS_DIR"/awg-exit-*.conf)"
        _kv cascade:n "$(cascade_count)"
        if dns_installed; then _kv dns "$(dns_running && echo up || echo off)"; else _kv dns none; fi
        _kv active "$(tunnel_conflict none)"
        _kv rudirect:b "$(_b rudirect_on)"
        _kv fail_block:b "$(_b tunfail_any_block)"
        _kv held "$(for n in $TUNFAIL_NAMES; do tunfail_held "$n" && tunfail_label "$n"; done | paste -sd, -)"
        # Счётчики интерфейсов туннелей (для карточек и сводки панели): есть — поднят
        for i in "$WARP_IF" "$XRAY_IF" "$T2S_IF"; do
          [[ -r "/sys/class/net/$i/statistics/rx_bytes" ]] || continue
          printf '%s\t%s\t%s\n' "$i" "$(_n cat "/sys/class/net/$i/statistics/rx_bytes")" \
            "$(_n cat "/sys/class/net/$i/statistics/tx_bytes")"
        done | _kvr ifs iface rx:n tx:n; } | api_obj ;;
    panic) tunnels_panic_reset quiet; ok "Туннели выключены — клиенты идут напрямую" ;;
    clients)
      case "${2:-}" in
        warp) file="$WARP_PEERS" ;; xray) file="$XRAY_PEERS" ;; t2s|tun2socks) file="$T2S_PEERS" ;;
        *) _api_usage "tunnels clients warp|xray|tun2socks"; return ;;
      esac
      # Списка ещё нет — туннель при включении возьмёт всех клиентов
      clients_name_ip | while IFS='|' read -r name ip; do
        if [[ ! -f "$file" ]] || peers_has "$file" "$ip"; then on=1; else on=0; fi
        printf '%s\t%s\t%s\n' "$name" "$ip" "$on"
      done | api_rows name ip on:b ;;
    client)
      [[ -n "${3:-}" ]] || { _api_usage "tunnels client warp|xray|tun2socks ИМЯ|all|none [on|off]"; return; }
      tunnel_client "$2" "$3" "${4:-}" ;;
    fail)
      case "${2:-}" in
        ""|list) tunfail_rows | api_rows name label mode enabled:b up:b held:b ;;
        set)
          [[ -n "${4:-}" ]] || { _api_usage "tunnels fail set warp|xray|t2s|exits|all direct|block"; return; }
          tunfail_set "$3" "$4" ;;
        *) _api_usage "tunnels fail [list]|set warp|xray|t2s|exits|all direct|block" ;;
      esac ;;
    *) _api_usage "tunnels status|panic|clients warp|xray|tun2socks|client warp|xray|tun2socks ИМЯ|all|none [on|off]|fail [list|set ...]" ;;
  esac
}

_api_warp() {
  local a="${1:-}" be
  shift || true
  be=$(warp_backend)
  case "$a" in
    status)
      _api_ro_prefetch units
      # Подпись страны — в этой оболочке: её же спросит текстовый журнал
      [[ -s "$WARP_SCOUT_COUNTRY" ]] && cc_label "$(cat "$WARP_SCOUT_COUNTRY" 2>/dev/null)" >/dev/null
      { _kv backend "$be"; _kv up:b "$(_b warp_is_up)"; _kv enabled:b "$(_b test -f "$WARP_STATE")"
        _kv configured:b "$(_b warp_configured)"
        _kv failed:b "$(_b test -f "$WARP_STATE.failed")"
        _kv health:b "$(_b unit_active awg-warp-healthcheck.timer)"
        _kv wg_possible:b "$(_b warp_wg_possible)"; _kv usque_possible:b "$(_b warp_usque_possible)"
        # Для карточки: интерфейс, адрес Cloudflare, рукопожатие (wg) и счётчики
        _kv iface "$WARP_IF"
        _kv endpoint "$([[ "$be" == wg ]] && sed -n 's/^[[:space:]]*Endpoint[[:space:]]*=[[:space:]]*//p' "$WARP_CONF" 2>/dev/null | head -1)"
        _kv hs:n "$(if [[ "$be" == wg ]]; then _n awk 'NR == 1 {print $2}' < <("$(warp_tool)" show "$WARP_IF" latest-handshakes 2>/dev/null); else echo 0; fi)"
        _kv rx:n "$(_n cat "/sys/class/net/$WARP_IF/statistics/rx_bytes")"
        _kv tx:n "$(_n cat "/sys/class/net/$WARP_IF/statistics/tx_bytes")"
        _kv scout "$([[ -x "$WARPSCOUT_BIN" ]] && _warpscout_version)"
        # Обфускация AmneziaWG в профиле (wg), автопилот и страна поиска узла
        _kv obfs "$([[ "$be" == wg ]] && warp_obfs_line)"
        _kv autopilot:b "$(_b test -f "$WARP_AUTOPILOT")"
        _kv country "$(cat "$WARP_SCOUT_COUNTRY" 2>/dev/null)"
        _kv country_label "$(cc_label "$(cat "$WARP_SCOUT_COUNTRY" 2>/dev/null)")"; } | api_obj
      warp_status ;;
    install) if [[ "$be" == wg ]]; then warp_wg_install; else warp_usque_install; fi ;;
    up) warp_up ;;
    down) warp_down ;;
    restart) warp_restart ;;
    # Для уведомлений бота: отвечает ли поднятый warp0. С health-check
    # проверяет он сам — тогда без пинга, кроме «probe ping» (бот ждёт конца
    # сбоя); failover — клиентов увёл health-check
    probe)
      local h=0
      unit_active awg-warp-healthcheck.timer && h=1
      { _kv up:b "$(_b warp_is_up)"; _kv health:b "$h"
        _kv failover:b "$(_b test -f "$WARP_STATE.failed")"
        if { (( ! h )) || [[ "${1:-}" == ping ]]; } && warp_is_up; then _kv ok:b "$(_b warp_ping)"; fi; } | api_obj ;;
    health)
      case "${1:-}" in
        on) warp_health_on ;; off) warp_health_off; ok "Health-check выключен" ;;
        *) _api_usage "warp health on|off" ;;
      esac ;;
    license)
      _api_secret "${1:-}"
      [[ -n "$REPLY" ]] || { _api_usage "warp license КЛЮЧ|- (- — ключ через stdin)"; return; }
      [[ "$be" == wg ]] || { err "Warp+ — только для бэкенда wg"; return 1; }
      warp_license_set "$REPLY" ;;
    import)
      [[ "$be" == wg ]] || { err "Импорт профиля — только для бэкенда wg"; return 1; }
      _api_stdin
      [[ -s "$API_IN" ]] || { err "Профиль wgcf-profile.conf передаётся через stdin"; return 1; }
      warp_import < "$API_IN" ;;
    endpoint) warp_endpoint_best "${1:-}" ;;
    # Страны с дата-центрами Cloudflare (по запросу — найденные): выбор страны поиска узла
    countries) py colo-countries "$@" > "$API_DATA" ;;
    obfs) warp_obfs_find "${1:-auto}" ;;
    autopilot) warp_autopilot "${1:-}" ;;
    scout-update) warpscout_update ;;
    backend)
      [[ "${1:-}" =~ ^(wg|usque)$ ]] || { _api_usage "warp backend wg|usque"; return; }
      warp_set_backend "$1" ;;
    remove) warp_uninstall ;;
    *) _api_usage "warp status|install|up|down|restart|probe [ping]|health on|off|license КЛЮЧ|import (stdin)|endpoint [СТРАНА|auto]|obfs [СТРАНА|auto]|countries [ЗАПРОС]|autopilot on|off|scout-update|backend wg|usque|remove" ;;
  esac
}

_api_xray() {
  local a="${1:-}"
  shift || true
  case "$a" in
    status)
      local inst=0 bal=off main="" obs='{}' outs=()
      # Конфиг — один Python на весь статус (и на текстовый журнал после него)
      _api_ro_prefetch clients; _xray_facts
      if xray_installed; then inst=1 bal=$_XF_BAL main=$_XF_MAIN obs=$_XF_OBS outs=("${_XF_OUTS[@]}"); fi
      { _kv installed:b "$inst"; _kv up:b "$(_b xray_is_up)"; _kv enabled:b "$(_b test -f "$XRAY_STATE")"
        _kv version "$(xray_version)"
        _kv mode "$(xray_state_get tun_mode)"
        printf '%s\n' "${_XF_TAGS[@]}" | _kvl tags
        _kv balancer "$bal"; _kv main "$main"; _kv obs:j "$obs"
        _kv per_client:b "$( (( inst )) && _b xray_tun_supported || echo 0)"
        xray_client_outs | tr '|' '\t' | _kvr clients name ip out
        # Выходы для карточек: протокол, защита, транспорт, адрес
        printf '%s\n' "${outs[@]}" | _kvr outs tag proto sec net host port:n name ms:n tcp:n at:n
        _kv ru:b "$(_b xray_ru_on)"; _kv fail "$(xray_fail)"; _kv why "$(xray_fail_why)"; _kv sub:b "$(_b xray_sub_any)"
        _kv sub_name "$(xray_sub_on && xray_sub_name)"
        # Подписки: номер, начало тегов её серверов, название — группы на экранах
        local sid
        for sid in $(xray_sub_ids); do _xsub_use "$sid"; printf '%s\t%s\t%s\n' "$sid" "$(_xsub_pfx)" "$(xray_sub_name)"; done \
          | _kvr subs id:n pfx name
        _xsub_use 1; } | api_obj
      xray_status ;;
    # Трафик через выход работающего Xray (бот: выход отвалился на ходу).
    # up — Xray и маршруты клиентов работают; ok — ответ через SOCKS Xray
    probe)
      local up=0 ok=0 why=""
      ip link show "$XRAY_IF" &>/dev/null && unit_active "$XRAY_ROUTING_UNIT" && up=1
      if (( up )); then why=$(socks_probe "$XRAY_SOCKS") && ok=1; fi
      { _kv up:b "$up"; _kv ok:b "$ok"; _kv why "$why"; } | api_obj ;;
    install) xray_install update ;;
    add)
      _api_secret "${1:-}"
      [[ -n "$REPLY" ]] || { _api_usage "xray add ССЫЛКА|- (- — ссылка через stdin)"; return; }
      xray_add_link "$REPLY" ;;
    del)
      [[ -n "${1:-}" ]] || { _api_usage "xray del ТЕГ"; return; }
      xray_del_tag "$1" ;;
    balancer)
      [[ "${1:-}" =~ ^(random|roundRobin|leastPing|leastLoad|off)$ ]] \
        || { _api_usage "xray balancer random|roundRobin|leastPing|leastLoad|off"; return; }
      xray_installed || { err "Xray не установлен"; return 1; }
      xray_balancer "$1" ;;
    # Observatory: url|interval|concurrency — только при leastPing/leastLoad
    observatory)
      xray_installed || { err "Xray не установлен"; return 1; }
      case "${1:-}" in
        ""|get) { _kv obs:j "$(py xray-observatory-get "$XRAY_CONF")"; } | api_obj ;;
        url|interval|concurrency)
          [[ -n "${2:-}" ]] || { _api_usage "xray observatory url|interval|concurrency ЗНАЧЕНИЕ"; return; }
          xray_observatory "$1" "$2" ;;
        *) _api_usage "xray observatory get|url URL|interval 10s|15s|30s|1m|2m|concurrency on|off" ;;
      esac ;;
    main)
      [[ -n "${1:-}" ]] || { _api_usage "xray main ТЕГ"; return; }
      xray_main_set "$1" ;;
    client)
      [[ -n "${2:-}" ]] || { _api_usage "xray client ИМЯ ТЕГ|default"; return; }
      xray_client_out "$1" "$2" ;;
    up) xray_up ;;
    down) xray_down ;;
    restart) xray_restart ;;
    ru)
      [[ "${1:-}" =~ ^(on|off)$ ]] || { _api_usage "xray ru on|off"; return; }
      xray_ru_set "$1" ;;
    ru-update) xray_ru_update ;;
    sub) _api_xray_sub "$@" ;;
    # Проверка выходов: все, названные или auto (таймер — не чаще раза в 50 минут)
    check) xray_check "$@" ;;
    diag) xray_diagnose ;;
    fix) xray_fix ;;
    remove) xray_uninstall ;;
    *) _api_usage "xray status|probe|install|add ССЫЛКА|del ТЕГ|balancer СТРАТЕГИЯ|observatory …|main ТЕГ|client ИМЯ ТЕГ|default|up|down|restart|ru on|off|ru-update|sub …|check [auto] [ТЕГ…]|diag|fix|remove" ;;
  esac
}

# Подписка Xray. Первым словом — номер подписки (1…9, без него — №1); list —
# все подписки и номер для новой. set — адрес первой строкой stdin (второй —
# название, можно без него); insecure — согласие на http; app — каким
# приложением представляться (custom — заголовки строками stdin); name — своё
# название; update auto без номера — все подписки (таймер)
_api_xray_sub() {
  local a url="" id=""
  if [[ "${1:-}" =~ ^[1-9]$ ]]; then id=$1; shift; fi
  a="${1:-status}"
  shift || true
  _xsub_use "${id:-1}"
  case "$a" in
    list)
      local n
      { _kv next:n "$(xray_sub_next || echo 0)"
        for n in $(xray_sub_ids); do
          _xsub_use "$n"
          printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$n" "$(xray_sub_name)" "$(xray_sub_site)" "$(_xsub_num COUNT)" \
            "$(_xsub_num EXCL)" "$(_xsub_num EXPIRE)" "$(xray_sub_app_label)" "$(_xsub_get ERROR | tr '\t' ' ')"
        done | _kvr subs id:n name site count:n excluded:n expire:n app_label error; } | api_obj ;;
    status)
      local upd every; upd=$(_xsub_num UPDATED); every=$(xray_sub_every)
      { _kv id:n "$XSUB_ID"; _kv set:b "$(_b xray_sub_on)"; _kv site "$(xray_sub_on && xray_sub_site)"
        _kv name "$(xray_sub_on && xray_sub_name)"; _kv only:b "$(_b xray_sub_only)"
        _kv filter "$(_xsub_get FILTER)"; _kv excluded:n "$(_xsub_num EXCL)"
        { xray_sub_on && cat "$(_xsub_all)" 2>/dev/null; } | _kvr servers tag name skip:b filt:b
        _kv insecure:b "$( [[ "$(_xsub_get INSECURE)" == 1 ]] && echo 1 || echo 0)"
        _kv title "$(_xsub_get TITLE)"; _kv count:n "$(_xsub_num COUNT)"; _kv skipped:n "$(_xsub_num SKIPPED)"
        _kv updated:n "$upd"; _kv checked:n "$(_xsub_num CHECKED)"; _kv error "$(_xsub_get ERROR)"
        _kv every:n "$every"; _kv next:n "$( (( upd && every )) && echo $(( upd + every * 3600 )) || echo 0)"
        _kv every_set "$(_xsub_get EVERY)"
        _kv up:n "$(_xsub_num UP)"; _kv down:n "$(_xsub_num DOWN)"; _kv total:n "$(_xsub_num TOTAL)"
        _kv expire:n "$(_xsub_num EXPIRE)"
        local got; got=$(_xsub_got)
        _kv app "$(_xsub_app)"; _kv got "$got"; _kv app_label "$(xray_sub_app_label)"
        _kv hwid:b "$([[ "$got" =~ ^(happ|incy|v2raytun)$ ]] && echo 1 || echo 0)"; _kv hwid_id "$(_xsub_hwid_show)"
        _xsub_hdr_show | _kvl headers; } | api_obj ;;
    set)
      local name=""
      _api_stdin
      { IFS= read -r url; IFS= read -r name; } < "$API_IN" || true
      url="${url%$'\r'}"; url="${url#"${url%%[![:space:]]*}"}"; url="${url%"${url##*[![:space:]]}"}"
      [[ -n "$url" ]] || { err "Адрес подписки передаётся первой строкой stdin"; return 1; }
      name=$(_xsub_name_ok "${name%$'\r'}") || { echo "$name"; return 1; }
      xray_sub_set "$url" "${1:-}" || return $?
      [[ -z "$name" ]] || xray_sub_name_set "$name" ;;
    name) xray_sub_name_set "${1:-}" ;;
    every) xray_sub_every_set "${1:-}" ;;
    # Исключения: первая строка stdin — фильтр по имени, дальше — теги по строке
    skip)
      local flt="" line skips=()
      _api_stdin
      { IFS= read -r flt; while IFS= read -r line; do line="${line//[[:space:]]/}"; [[ -n "$line" ]] && skips+=("$line"); done; } < "$API_IN" || true
      xray_sub_skip "${flt%$'\r'}" "${skips[@]}" ;;
    update) if [[ -z "$id" && "${1:-}" == auto ]]; then xray_sub_update_all; else xray_sub_update "${1:-}"; fi ;;
    off) [[ -z "${1:-}" || "$1" == down ]] || { _api_usage "xray sub off [down]"; return; }
         xray_sub_off "${1:-}" ;;
    app)
      case "${1:-}" in
        auto|v2rayn|happ|incy|v2raytun) xray_sub_app "$1" ;;
        custom) _api_stdin; xray_sub_app custom "$API_IN" ;;
        *) _api_usage "xray sub app auto|v2rayn|happ|incy|v2raytun|custom (заголовки — stdin)" ;;
      esac ;;
    *) _api_usage "xray sub [status]|set [insecure] (адрес и название — stdin)|update|off [down]|app ПРИЛОЖЕНИЕ|name [НАЗВАНИЕ]|every auto|0…24|skip (фильтр и теги — stdin); перед действием — номер подписки 1…9; list" ;;
  esac
}

_api_t2s() {
  case "${1:-}" in
    status) { _kv up:b "$(_b t2s_is_up)"; _kv proxy "$(t2s_proxy_mask "$(t2s_proxy)")"; } | api_obj ;;
    up)
      _api_secret "${2:-}"
      t2s_up "$REPLY" ;;
    down) t2s_down ;;
    remove) t2s_uninstall ;;
    *) _api_usage "t2s status|up [[логин:пароль@]IP:ПОРТ|-]|down|remove" ;;
  esac
}

_api_exits() {
  local a="${1:-}" n
  shift || true
  case "$a" in
    status)
      _api_ro_prefetch units
      { _kv up:b "$(_b exits_is_up)"; _kv mode "$(exits_state_get mode)"; _kv new "$(exits_new_get)"
        _kv balancer "$(exits_state_get balancer)"; _kv single "$(exits_state_get single_exit)"
        exits_order | _kvl order; _kv active "$(exits_is_up && exits_shared_now)"
        _kv watch:b "$(_b unit_active "$EXITS_HEALTH_TIMER")"; _kv block:b "$(_b tunfail_block exits)"
        exits_node_rows | _kvr nodes name up:b endpoint hs:n rx:n tx:n proto health since:n why || true; } | api_obj
      # Проверка выхода в интернет через каждую ноду (до 5 с на ноду) — только по
      # «exits status check», для экрана exit-нод: список клиентов, обзор и туннели
      # зовут status на каждом открытии и ждать её не должны
      exits_status; exits_list "$([[ "${1:-}" == check ]] || echo fast)" ;;
    add)
      [[ -n "${1:-}" ]] || { _api_usage "exits add ИМЯ < конфиг"; return; }
      _api_stdin
      [[ -s "$API_IN" ]] || { err "Конфиг ноды передаётся через stdin"; return 1; }
      exits_node_add "$1" "$API_IN" || return 1
      exits_reapply ;;
    del)
      [[ -n "${1:-}" ]] || { _api_usage "exits del ИМЯ"; return; }
      exits_node_del "$1" ;;
    up) exits_up "${1:-}" ;;
    down) exits_down ;;
    balance)
      [[ -n "${1:-}" ]] || { _api_usage "exits balance single НОДА|ecmp"; return; }
      exits_balance "$1" "${2:-}" ;;
    order)
      [[ -n "${1:-}" ]] || { _api_usage "exits order НОДА [НОДА...]"; return; }
      exits_set_order "$@" ;;
    mode) exits_mode "${1:-}" ;;
    new) exits_new "${1:-}" ;;
    client)
      # all / none без второго аргумента — все клиенты; с ним — клиент с таким именем
      [[ "${1:-}" == all || "${1:-}" == none || -n "${2:-}" ]] || { _api_usage "exits client ИМЯ off|shared|НОДА | all | none"; return; }
      exits_client "$1" "${2:-}" ;;
    *) _api_usage "exits status [check]|add ИМЯ (stdin)|del ИМЯ|up [all|peers]|down|mode all|peers|balance single НОДА|ecmp|order НОДА...|new off|shared|client ИМЯ off|shared|НОДА|all|none" ;;
  esac
}

_api_cascade() {
  local a="${1:-}" p in dst out cm on
  shift || true
  case "$a" in
    list)
      cascade_rules | while IFS='|' read -r p in dst out cm; do
        on=0
        grep -qE -- "$(cascade_tag "$p" "$in")\"?( |$)" <<< "$(iptables-save -t nat 2>/dev/null)" && on=1
        printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$p" "$in" "$dst" "$out" "$cm" "$on"
      done | api_rows proto in:n dst out:n comment applied:b ;;
    add)
      [[ -n "${3:-}" ]] || { _api_usage "cascade add udp|tcp|both ПОРТ IP [ПОРТ_ЦЕЛИ] [КОММЕНТАРИЙ]"; return; }
      cascade_rule_add "$1" "$2" "$3" "${4:-$2}" "${*:5}" ;;
    del)
      [[ -n "${2:-}" ]] || { _api_usage "cascade del udp|tcp ПОРТ"; return; }
      cascade_rule_del "$1" "$2" ;;
    reapply) cascade_reapply ;;
    clear) cascade_clear ;;
    remove) cascade_uninstall quiet ;;
    diag) cascade_diagnose ;;
    *) _api_usage "cascade list|add ...|del ПРОТО ПОРТ|reapply|clear|remove|diag" ;;
  esac
}

# РФ напрямую: клиенты в туннеле — к сетям России мимо него.
_api_rudirect() {
  local a="${1:-}" p b e
  shift || true
  case "$a" in
    ""|status)
      read -r p b <<< "$(rudirect_counters)"
      { _kv enabled:b "$(_b rudirect_on)"; _kv active:b "$(_b rudirect_rules_ok)"
        read -r -a e <<< "$(_rud_get ENTRIES)"
        _kv ru:n "${e[0]:-0}"; _kv mine:n "${e[1]:-0}"; _kv excl:n "${e[2]:-0}"
        _kv updated:n "$(_rud_get UPDATED)"; _kv src "$(_rud_get SRC)"; _kv error "$(_rud_get ERROR)"
        _kv packets:n "${p:-0}"; _kv bytes:n "${b:-0}"
        rudirect_list direct | _kvl direct
        rudirect_list tunnel | _kvl tunnel
        _kv xray_ru:b "$(_b xray_ru_on)"; _kv tg:b "$(_b rudirect_tg_on)"
        _kv abroad "$(rudirect_abroad || true)"; } | api_obj ;;
    on) rudirect_enable ;;
    off) rudirect_disable ;;
    update) rudirect_update ;;
    repair) rudirect_repair ;;
    tg) rudirect_tg_set "${1:-}" ;;
    add)
      [[ -n "${2:-}" ]] || { _api_usage "rudirect add direct|tunnel АДРЕС"; return; }
      rudirect_list_add "$1" "$2" ;;
    del)
      [[ -n "${2:-}" ]] || { _api_usage "rudirect del direct|tunnel АДРЕС|all"; return; }
      rudirect_list_del "$1" "$2" ;;
    *) _api_usage "rudirect status|on|off|update|repair|tg on|off|add direct|tunnel АДРЕС|del direct|tunnel АДРЕС|all" ;;
  esac
}

# Точки входа (каскад). Строка с пустым именем — «напрямую», первая в списке.
# check — итог последней проверки (ok|fail|unknown, пусто — не проверялся):
# по нему бот и панель решают, можно ли выдавать вход клиентам.
_api_entry() {
  local a="${1:-}"
  shift || true
  case "$a" in
    ""|list)
      server_exists || { err "Сервер не создан"; return 1; }
      { printf '\t%s\t%s\t%s\tok\t0\n' "$(entry_direct)" "$(py entry "$SERVER_CONF" direct | grep -c . || true)" \
          "$([[ -z "$(entry_default_get)" ]] && echo 1 || echo 0)"
        _entry_rows_checked; } | api_rows name addr clients:n default:b check checked:n ;;
    clients)
      [[ -n "${2:-}" ]] || { _api_usage "entry clients ИМЯ|direct КЛИЕНТ,КЛИЕНТ..."; return; }
      entry_assign_clients "$1" "$2" || return 1
      cut -f1 <<< "$ENTRY_OUT" | api_list ;;
    add)
      [[ -n "${2:-}" ]] || { _api_usage "entry add ИМЯ ХОСТ:ПОРТ"; return; }
      entry_add "$1" "$2" ;;
    add-ipv6)
      entry_add_ipv6 "${1:-}" || return 1
      { _kv name "$ENTRY_NAME"; _kv addr "$(py entry "$SERVER_CONF" get "$ENTRY_NAME")"; } | api_obj ;;
    set)
      [[ -n "${2:-}" ]] || { _api_usage "entry set ИМЯ ХОСТ:ПОРТ"; return; }
      entry_set "$1" "$2" ;;
    del)
      [[ -n "${1:-}" ]] || { _api_usage "entry del ИМЯ"; return; }
      entry_del "$1" ;;
    check)
      [[ -n "${1:-}" ]] || { _api_usage "entry check ИМЯ"; return; }
      entry_check "$1" ;;
    default)
      [[ -n "${1:-}" ]] || { _api_usage "entry default ИМЯ|direct"; return; }
      entry_default "$1" ;;
    all)
      [[ -n "${1:-}" ]] || { _api_usage "entry all ИМЯ|direct"; return; }
      entry_assign_all "$1" ;;
    *) _api_usage "entry list|add ИМЯ ХОСТ:ПОРТ|add-ipv6 [ИМЯ]|set ИМЯ ХОСТ:ПОРТ|del ИМЯ|check ИМЯ|default ИМЯ|direct|all ИМЯ|direct|clients ИМЯ|direct A,B" ;;
  esac
}

_api_dns() {
  local a="${1:-}" i
  shift || true
  case "$a" in
    status)
      { _kv installed:b "$(_b dns_installed)"; _kv running:b "$(_b dns_running)"
        _kv intercept:b "$(_b dns_rules_ok)"
        _kv upstream "$(sed -n 's/^server_names[[:space:]]*=[[:space:]]*//p' "$DNS_PROXY_CONF" 2>/dev/null | tr -d "[]'\"" | head -1)"
        for i in "${DNS_PRESETS[@]}"; do printf '%s\t%s\n' "${i%%|*}" "${i#*|}"; done | _kvr presets names label
        for i in "${DNS_POPULAR[@]}"; do printf '%s\t%s\n' "${i%%|*}" "${i#*|}"; done | _kvr popular name label
      } | api_obj
      dns_status ;;
    install) dns_install "${1:-}" ;;
    restart) dns_restart ;;
    upstream)
      [[ -n "${1:-}" ]] || { _api_usage "dns upstream ИМЯ[,ИМЯ...]"; return; }
      dns_set_upstream "$*" ;;
    remove) dns_uninstall "${1:-}" ;;
    *) _api_usage "dns status|install [force]|restart|upstream ИМЕНА|remove [purge]" ;;
  esac
}

_api_wgobf() {
  local a="${1:-}" name dir f dump now pub ip hs rx tx u="" uout=""
  shift || true
  case "$a" in
    status)
      # Настройки и службы профилей — раз на вызов; ufw медленный (Python) — один
      # вызов на все порты (и с диска, пока правила те же)
      _api_ro_prefetch units wgobf
      wgobf_installed && { uout=$(ufw_status_text); u=$(ufw_port_state "$(wgobf_get PORT)/udp" "$uout"); }
      { _kv installed:b "$(_b wgobf_installed)"; _kv running:b "$(_b wgobf_running)"
        _kv version "$WGOBF_VERSION"
        if wgobf_installed; then
          _kv endpoint "$(wgobf_get ENDPOINT):$(wgobf_get PORT)"; _kv masking "$(wgobf_get MASKING)"
          _kv clean:b "$(wgobf_get ALLOW_CLEAN)"; _kv clients:n "$(wgobf_clients | grep -c . || true)"
          # off — UFW выключен; closed — включён, а порт обфускатора не открыт
          _kv ufw "$u"
          # Выход для всех и новых клиентов и туннели на выбор: none | off | up,
          # свои выходы Xray (если Xray их умеет) и exit-ноды
          _kv route "$(r=$(wgobf_get ROUTE); echo "${r:-direct}")"
          _kv warp "$(if warp_is_up; then echo up; elif warp_configured; then echo off; else echo none; fi)"
          _kv xray "$(if ! xray_installed; then echo none; elif xray_is_up; then echo up; else echo off; fi)"
          { xray_installed && xray_tun_supported && xray_tags; } | _kvl xray_tags
          _kv exits "$(if [[ -z "$(exits_nodes)" ]]; then echo none; elif exits_is_up; then echo up; else echo off; fi)"
          exits_nodes | _kvl exit_nodes
          # Основной профиль (max-dummy, idle-timeout), профили, профиль новых и IPv6 в туннеле
          _wgobf_preset main; _kv dummy:n "$PP_DUMMY"; _kv idle:n "$PP_IDLE"
          _kv default "$(wgobf_default_preset)"; _kv ph_version "$WGOBF_PH_VERSION"
          _api_wgobf_presets "$uout" | _kvr presets name port:n masking obfb:n dummy:n idle:n engine running:b clients:n ufw
          _kv ipv6:b "$([[ "$(wgobf_get IPV6)" == 1 ]] && echo 1 || echo 0)"; _kv net6 "$(wgobf_get NET6)"
          _kv ipv6_why "$(wgobf_ipv6_why 2>/dev/null || true)"
        fi; } | api_obj
      wgobf_installed && wgobf_status "$u" "$uout"
      return 0 ;;
    install) wgobf_install_opts "$@" ;;
    presets)
      wgobf_installed || { echo '[]' > "$API_DATA"; return 0; }
      _api_wgobf_presets "$(ufw_status_text)" | api_rows name port:n masking obfb:n dummy:n idle:n engine running:b clients:n ufw ;;
    preset)
      a="${1:-}"; shift || true
      case "$a" in
        add) wgobf_preset_add "$@" ;; set) wgobf_preset_set "$@" ;;
        del) wgobf_preset_del "${1:-}" ;; default) wgobf_preset_default "${1:-}" ;;
        key) wgobf_rotate_key "${1:-}" ;;
        *) _api_usage "wgobf preset add|set ИМЯ [port=] [masking=STUN|NONE|MEDIA] [obfb=] [dummy=] [idle=]|del|default|key ИМЯ" ;;
      esac ;;
    assign) wgobf_assign "${1:-}" "${2:-}" ;;
    ipv6) wgobf_ipv6 "${1:-}" ;;
    clients)
      wgobf_installed || { echo '[]' > "$API_DATA"; return 0; }
      # Конфиг, маршруты, профили и счётчики WireGuard — по разу на весь список,
      # дальше без программ на клиента (было по десятку awk и grep на каждого)
      local -A hsm=() rxm=() txm=()
      local route preset ip6 k
      _wgobf_peers_load; _wgobf_routes_load; _wgobf_client_presets
      now=${EPOCHSECONDS:-$(date +%s)}
      while IFS=$' \t' read -r k _ _ _ hs rx tx _; do
        [[ -n "$k" && -z "${hsm[$k]+x}" ]] || continue
        hsm[$k]=$hs; rxm[$k]=$rx; txm[$k]=$tx
      done < <(wg show "$WGOBF_IF" dump 2>/dev/null | tail -n +2 || true)
      while IFS= read -r name; do
        if [[ -n "$name" ]]; then
          pub=${_WPP[$name]:-}; _wgobf_ips "${_WPA[$name]:-}"; ip=$_WIP4; ip6=$_WIP6; preset=${_WCP[$name]:-main}
        else
          pub=$(wgobf_client_pub "$name"); ip=$(wgobf_client_ip "$name"); ip6=$(wgobf_client_ip6 "$name")
          preset=$(wgobf_client_preset "$name")
        fi
        if [[ -n "$ip" ]]; then route=${_WRT[$ip]:-direct}; else route=$(wgobf_route_of "$ip"); fi
        # Рукопожатие и трафик с подъёма wgobf0 (счётчики WireGuard)
        hs="" rx="" tx=""          # у нового клиента строки в dump нет: прошлый не тянется
        [[ -n "$pub" ]] && { hs=${hsm[$pub]:-}; rx=${rxm[$pub]:-}; tx=${txm[$pub]:-}; }
        [[ "${hs:-}" =~ ^[0-9]+$ ]] && (( hs > 0 )) && hs=$((now - hs)) || hs=""
        [[ "${rx:-}" =~ ^[0-9]+$ ]] || rx=0; [[ "${tx:-}" =~ ^[0-9]+$ ]] || tx=0
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$name" "$ip" "$hs" "$rx" "$tx" "$route" "$preset" "$pub" "$ip6"
      done < <(wgobf_clients) | api_rows name ip ago:n rx:n tx:n route preset pub ip6 ;;
    route) wgobf_route_set "${1:-}" "${2:-}" ;;
    rename)
      [[ -n "${1:-}" && -n "${2:-}" ]] || { _api_usage "wgobf rename СТАРОЕ НОВОЕ"; return; }
      wgobf_installed || { err "WG + обфускатор не установлен"; return 1; }
      wgobf_rename_client "$1" "$2" ;;
    add|del|bundle)
      name="${1:-}"
      [[ -n "$name" ]] || { _api_usage "wgobf $a ИМЯ"; return; }
      wgobf_installed || { err "WG + обфускатор не установлен"; return 1; }
      case "$a" in
        add) wgobf_add_client "$name" "${2:-}" || return 1 ;;
        del) wgobf_delete_client "$name"; return ;;
        bundle) grep -qxF -- "$name" <<< "$(wgobf_clients)" || { err "Клиента $name нет"; return 1; } ;;
      esac
      dir="$WGOBF_CLIENTS/$name"
      wgobf_bundle_fresh "$name" || return 1
      { _kv name "$name"; _kv dir "$dir"; _kv phobos:f "$dir/phobos-link.txt"
        _kv preset "$(wgobf_client_preset "$name")"; _kv pub "$(wgobf_client_pub "$name")"
        for f in wg.conf obfuscator.conf wg-direct.conf phobos.conf keenetic.txt README.txt install-linux.sh; do
          if [[ -f "$dir/$f" ]]; then printf '%s\t%s\n' "$f" "$dir/$f"; fi
        done | _kvr files name path; } | api_obj ;;
    restart) wgobf_installed || { err "WG + обфускатор не установлен"; return 1; }
             wgobf_restart && ok "Перезапущено" ;;
    masking) wgobf_set_masking "${1:-}" ;;
    clean) wgobf_set_clean "${1:-}" ;;
    rotate-key) wgobf_rotate_key ;;
    remove) wgobf_remove quiet ;;
    *) _api_usage "wgobf status|install [ключ=значение...]|clients|add ИМЯ [ПРОФИЛЬ]|del|bundle ИМЯ|rename СТАРОЕ НОВОЕ|route ИМЯ|all direct|warp|xray[:выход]|exits[:нода]|restart|masking STUN|NONE|clean 0|1|rotate-key|presets|preset ...|assign КЛИЕНТ ПРОФИЛЬ|ipv6 on|off|remove" ;;
  esac
}

# Профили: основной первым — имя, порт, маскировка, obfuscate-bytes (в конфигах),
# max-dummy, idle, движок, служба работает, клиентов, порт в UFW (off|open|closed)
_api_wgobf_presets() {  # вывод ufw status
  local p u
  _wgobf_client_presets
  for p in main $(wgobf_presets); do
    _wgobf_preset "$p" || continue
    if [[ "$p" == main ]]; then u="$WGOBF_UNIT"; else u=$(_wgobf_preset_unit "$p"); fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$p" "$PP_PORT" "$PP_MASK" "$PP_EOBFB" "$PP_DUMMY" "$PP_IDLE" \
      "$(_wgobf_engine "$PP_MASK" "$PP_OBFB")" "$(_b unit_active "$u")" "${_WPC[$p]:-0}" \
      "$(ufw_port_state "$PP_PORT/udp" "${1:-}")"
  done
}

# ── Обновление, бот, удаление ─────────────────────────────
_api_update() {
  local a="${1:-}" v c
  shift || true
  case "$a" in
    status)
      v=$(update_available || true)
      { _kv version "$VERSION_SHOW"; _kv channel "$UPDATE_CHANNEL"; _kv repo "$UPDATE_REPO"
        _kv available "$v"; _kv code "$(update_code_kind)"; _kv bot "$(bot_version)"
        _kv bot_available "$(update_bot_available || true)"; _kv stats:b "$(_b stats_on)"; } | api_obj ;;
    check)
      v=$(update_peek) || { err "Канал обновлений недоступен ($UPDATE_REPO)"; return 1; }
      { _kv version "$VERSION_SHOW"; _kv latest "$v"; _kv channel "$UPDATE_CHANNEL"
        _kv newer:b "$( (( 10#$(ver_num "$v") > 10#$(ver_num "$VERSION") )) && echo 1 || echo 0)"
        _kv code "$(update_code_kind)"; _kv bot "$(bot_version)"
        _kv bot_latest "$(awk '{print $1; exit}' "$UPDATE_CACHE.bot" 2>/dev/null)"
        _kv bot_available "$(update_bot_available || true)"; } | api_obj
      info "Текущая: $VERSION, в канале: $v" ;;
    install)
      # Одна кнопка «Обновить»: awg2, затем бот и панель — по порядку. Бота и
      # панель ставит уже новый awg2 (--update-code); он же перезапускает их
      # в самом конце — задача идёт своей службой и перезапуск переживает
      update_fetch || return 1
      update_install "${1:-}" || return 1
      # Служебные скрипты перегенерирует уже новая версия
      v="$SCRIPT_PATH"; [[ -f "$v" ]] || v="$API_SELF"
      "$v" api version >/dev/null 2>&1 || true
      if ! "$v" --update-code "${1:-}"; then
        err "awg2 обновлён до $UPDATE_NEW, а бот и панель — нет: повтори «Обновить»"
        return 1
      fi
      { _kv version "$UPDATE_NEW"; _kv bot "$(bot_version)"; } | api_obj ;;
    channel)
      update_channel_set "${1:-}" || return 1
      ok "Канал: $(update_channel_label)" ;;
    stats) stats_set "${1:-}" ;;
    changelog)
      update_changelog_fetch || { err "Список изменений недоступен ($UPDATE_REPO)"; return 1; }
      # В CHANGELOG канала версия новее, чем помнит кэш проверки (он живёт до
      # часа), — спросить канал сейчас: иначе «Доступна» и кнопка показали бы
      # прошлую версию, а обновление поставило бы новую
      v=$(grep -m1 -oE '^## v[0-9]+\.[0-9]+\.[0-9]+' <<< "$UPDATE_CHANGELOG" | cut -c4-)
      c=$(awk '{print $1; exit}' "$UPDATE_CACHE" 2>/dev/null)
      [[ "$c" =~ ^v?[0-9]+\.[0-9]+ ]] || c="v0.0.0"
      if [[ -n "$v" ]] && (( 10#$(ver_num "$v") > 10#$(ver_num "$c") )); then update_peek >/dev/null || true; fi
      py changelog-json "$VERSION" "$(update_available || true)" <<< "$UPDATE_CHANGELOG" > "$API_DATA" ;;
    *) _api_usage "update status|check|install [force]|channel stable|beta|changelog|stats on|off" ;;
  esac
}

_api_bot() {
  local a="${1:-}" line
  shift || true
  case "$a" in
    status)
      { _kv installed:b "$(_b bot_installed)"; _kv active:b "$(_b unit_active "$BOT_UNIT")"
        _kv version "$(bot_version)"; _kv proxy "$(bot_proxy_mask "$(bot_proxy_get)")"; } | api_obj ;;
    restart) unit_active "$BOT_UNIT" || { err "Бот не запущен"; return 1; }; bot_restart ;;
    # Бот и панель — из канала (не из архива на диске), и при одной веб-панели тоже
    update) [[ -n "$(update_code_kind)" ]] || { err "Ни бота, ни веб-панели нет"; return 1; }; update_code force ;;
    proxy)
      case "${1:-}" in
        get) { _kv proxy "$(bot_proxy_mask "$(bot_proxy_get)")"; } | api_obj ;;
        check)
          line=$(bot_proxy_get)
          [[ -n "$line" ]] || { info "Прокси не задан — бот ходит напрямую"; return 0; }
          if bot_proxy_probe "$line"; then ok "Через прокси Telegram отвечает"
          else err "Через прокси Telegram не отвечает"; return 1; fi ;;
        candidates)
          while IFS= read -r line; do
            printf '%s\t%s\t%s\n' "$(bot_proxy_mask "${line%%|*}")" "${line#*|}" "$([[ "$line" == *"НЕ отвечает" ]] && echo 0 || echo 1)"
          done < <(_bot_proxy_candidates) | api_rows url label ok:b ;;
        set)
          _api_secret "${2:-}"
          [[ -n "$REPLY" ]] || { _api_usage "bot proxy set URL|- [force] (- — адрес через stdin)"; return; }
          bot_proxy_set "$REPLY" "${3:-}" ;;
        clear) bot_proxy_set "" ;;
        *) _api_usage "bot proxy get|check|candidates|set URL [force]|clear" ;;
      esac ;;
    webapp)
      case "${1:-}" in
        get) { _kv port "$(webapp_port)"; _kv url "$(webapp_url || true)"; } | api_obj ;;
        port) webapp_port_set "${2:-}" ;;
        *) _api_usage "bot webapp get|port ПОРТ|off" ;;
      esac ;;
    uninstall) bot_uninstall quiet ;;
    *) _api_usage "bot status|restart|update|proxy ...|webapp ...|uninstall" ;;
  esac
}

# ── HTTPS-сертификат ──────────────────────────────────────
_api_cert() {
  local a="${1:-status}"
  shift || true
  case "$a" in
    status)
      { _kv installed:b "$(_b cert_installed)"; _kv kind "$(cert_get kind)"; _kv name "$(cert_get name)"
        _kv source "$(cert_get source)"
        _kv expires:n "$(cert_expires)"; _kv renew:b "$(_b unit_enabled "$CERT_TIMER")"
        _kv port80 "$(cert_port80_holder)"; _kv port80_unit "$(cert_port80_unit)"
        _kv found:n "$(cert_find | grep -c . || true)"; _kv ip "$(public_ip_cached)"; } | api_obj ;;
    find) cert_find | api_rows name source cert key expires:n ;;
    use)
      [[ -n "${1:-}" ]] || { _api_usage "cert use ПУТЬ_СЕРТИФИКАТА (из cert find)"; return; }
      cert_use "$1" && webapp_fw ;;
    issue) cert_issue "$@" && webapp_fw ;;
    remove) cert_remove ;;
    *) _api_usage "cert status|find|use ПУТЬ|issue ip [pause]|issue domain ИМЯ [pause]|remove" ;;
  esac
}

# ── Веб-панель ────────────────────────────────────────────
# Пароль в ответе — только новый, сгенерированный здесь (install, password):
# на сервере лежит лишь его хеш, прежний показать нельзя.
_api_web_access() {
  { _kv url "$(web_url)"; _kv user "$(web_conf_get WEB_USER)"; _kv password "${WEB_PASS_SHOWN:-}"; } | api_obj
}

_api_web() {
  local a="${1:-status}"
  shift || true
  case "$a" in
    status)
      { _kv installed:b "$(_b web_installed)"; _kv active:b "$(_b web_active)"
        if web_installed; then
          _kv url "$(web_url)"; _kv user "$(web_conf_get WEB_USER)"; _kv port:n "$(web_conf_get WEB_PORT)"
          # Доступ: all | ip | vpn, список адресов и адрес панели изнутри VPN
          _kv access "$(web_access_mode)"; web_access_allow | _kvl allow
          _kv vpn_url "$(web_vpn_url 2>/dev/null)"; web_vpn_nets | _kvl vpn_nets
        fi
        _kv cert:b "$(_b cert_installed)"; _kv cert_name "$(cert_get name)"; _kv cert_expires:n "$(cert_expires)"
      } | api_obj ;;
    install)
      web_installed && { err "Веб-панель уже установлена — новый пароль: web password"; return 1; }
      web_install_auto && _api_web_access ;;
    password) web_password_new && _api_web_access ;;
    path) web_path_new && _api_web_access ;;
    restart|start)
      web_installed || { err "Веб-панель не установлена"; return 1; }
      web_restart ;;
    stop) web_stop ;;
    access) web_access_set "$@" ;;
    remove) web_installed || { err "Веб-панель не установлена"; return 1; }; web_remove quiet ;;
    *) _api_usage "web status|install|password|path|restart|start|stop|access all|vpn|ip АДРЕС...|remove" ;;
  esac
}

# ── Антисканер ────────────────────────────────────────────
_api_antiscan_lists() {  # id<TAB>подпись<TAB>включён<TAB>записей
  local id file label min n on f
  while IFS=$'\t' read -r id file label min; do
    f="$ANTISCAN_DIR/lists/$id.list" n=0 on=0
    [[ -f "$f" ]] && n=$(( $(_antiscan_parse 4 < "$f" | wc -l) + $(_antiscan_parse 6 < "$f" | wc -l) ))
    [[ " $(_antiscan_enabled_lists) " == *" $id "* ]] && on=1
    printf '%s\t%s\t%s\t%s\n' "$id" "$label" "$on" "$n"
  done < <(_antiscan_lists)
}

_api_antiscan() {
  local a="${1:-status}" e on=0
  shift || true
  case "$a" in
    status)
      read -r -a e <<< "$(_antiscan_get ENTRIES)"
      antiscan_on && on=1
      { _kv enabled:b "$on"; _kv active:b "$( (( on )) && _b antiscan_rules_ok || echo 0)"
        _kv v4:n "${e[0]:-0}"; _kv v6:n "${e[1]:-0}"
        _kv updated:n "$(_antiscan_get UPDATED)"; _kv error "$(_antiscan_get ERROR)"
        _kv dropped:n "$( (( on )) && antiscan_dropped || echo 0)"
        _api_antiscan_lists | _kvr lists id name on:b entries:n
        if (( on )); then antiscan_top 5 | _kvr top packets:n net org; else _kv top:j '[]'; fi
        _antiscan_allow_rows | _kvl allow
        _antiscan_ssh_peers | _kvl ssh || true
      } | api_obj ;;
    on) antiscan_enable ;;
    off) antiscan_disable ;;
    update) antiscan_update ;;
    lists) antiscan_lists_set "$@" ;;
    allow) antiscan_allow "$@" ;;
    *) _api_usage "antiscan status|on|off|update|lists scan,skipa,gov|allow add|del АДРЕС" ;;
  esac
}

# ── VK и Max мимо VPN ─────────────────────────────────────
_api_vkblock() {
  local a="${1:-status}" e on=0
  shift || true
  case "$a" in
    status)
      read -r -a e <<< "$(_vkblock_get ENTRIES)"
      vkblock_on && on=1
      { _kv enabled:b "$on"; _kv active:b "$( (( on )) && _b vkblock_rules_ok || echo 0)"
        _kv v4:n "${e[0]:-0}"; _kv v6:n "${e[1]:-0}"
        _kv updated:n "$(_vkblock_get UPDATED)"; _kv error "$(_vkblock_get ERROR)"
        _kv dropped:n "$( (( on )) && vkblock_dropped || echo 0)"
      } | api_obj ;;
    on) vkblock_enable ;;
    off) vkblock_disable ;;
    update) vkblock_update ;;
    *) _api_usage "vkblock status|on|off|update" ;;
  esac
}

# ── РФ мимо VPN ───────────────────────────────────────────
_api_rublock() {
  local a="${1:-status}" on=0
  shift || true
  case "$a" in
    status)
      rublock_on && on=1
      { _kv enabled:b "$on"; _kv active:b "$( (( on )) && _b rublock_rules_ok || echo 0)"
        _kv nets:n "$(_rublock_get ENTRIES)"
        _kv updated:n "$(_rublock_get UPDATED)"; _kv src "$(_rublock_get SRC)"; _kv error "$(_rublock_get ERROR)"
        _kv blocked:n "$( (( on )) && rublock_blocked || echo 0)"
        _kv rudirect:b "$(_b rudirect_on)"
        _kv home:b "$(_b test "$(server_country)" = RU)"
      } | api_obj ;;
    on) rublock_enable ;;
    off) rublock_disable ;;
    update) rublock_update ;;
    *) _api_usage "rublock status|on|off|update" ;;
  esac
}

# ── Почта: порт 25 ────────────────────────────────────────
_api_smtpblock() {
  local a="${1:-status}" on=0
  shift || true
  case "$a" in
    status)
      smtpblock_on && on=1
      { _kv enabled:b "$on"; _kv active:b "$( (( on )) && _b smtpblock_rules_ok || echo 0)"
        _kv dropped:n "$( (( on )) && smtpblock_dropped || echo 0)"
      } | api_obj ;;
    on) smtpblock_enable ;;
    off) smtpblock_disable ;;
    *) _api_usage "smtpblock status|on|off" ;;
  esac
}

# ── Перенос из Amnezia (Docker) ───────────────────────────
# Страна сервера (флаг в шапке панели): вручную или снова по геосервисам;
# refresh — спросить геосервисы сейчас, не дожидаясь суток
_api_country() {
  local a="${1:-}"
  case "$a" in
    set) [[ -n "${2:-}" ]] || { _api_usage "country set КОД|auto"; return; }
         country_set "$2" ;;
    refresh) country_refresh
             { _kv country "$(server_country)"; _kv country_auto "$(country_auto)"; _kv votes "$(country_votes)"; } | api_obj
             info "По геосервисам: $(country_auto || true) ($(country_votes || true))" ;;
    *) _api_usage "country set КОД|auto | refresh" ;;
  esac
}

_api_amnezia() {
  local a="${1:-status}" c running=0
  case "$a" in
    status)
      c=$(amnezia_container) || c=""
      [[ -n "$c" ]] && amnezia_running "$c" && running=1
      { _kv container "$c"; _kv running:b "$running"; _kv migrated:b "$(_b amnezia_migrated)"
        _kv server:b "$(_b server_exists)"; } | api_obj ;;
    scan) amnezia_scan_json > "$API_DATA" ;;
    migrate) amnezia_migrate ;;
    revert) amnezia_revert ;;
    remove) amnezia_remove ;;
    *) _api_usage "amnezia status|scan|migrate|revert|remove" ;;
  esac
}

_api_uninstall() {
  local o
  for o in "$@"; do [[ "$o" =~ ^(bot|wgobf|web|self)$ ]] || { _api_usage "uninstall [bot] [wgobf] [web] [self]"; return; }; done
  uninstall_all "$@"
}

# ── Журналы ───────────────────────────────────────────────
_api_log() {
  local name="${1:-}" n="${2:-60}" file="" unit="" u units=()
  [[ "$n" =~ ^[0-9]+$ ]] && (( n >= 1 && n <= 500 )) || n=60
  case "$name" in
    manager) file="$LOG_FILE" ;;         install) file="$INSTALL_LOG" ;;
    module) file="$MOD_LOG" ;;           expire) file="$EXPIRE_LOG" ;;
    cascade) file="$CASCADE_LOG" ;;      warp-health) file="$WARP_HEALTH_LOG" ;;
    dns-health) file="$DNS_HEALTH_LOG" ;; usque) file="$USQUE_LOG" ;;
    awg) unit="awg-quick@$AWG_IF" ;;     warp) unit=awg-warp.service ;;
    xray) unit="$XRAY_UNIT $XRAY_ROUTING_UNIT" ;; xray-routing) unit="$XRAY_ROUTING_UNIT" ;;
    tun2socks) unit="$T2S_UNIT" ;;       exits) unit="$EXITS_UNIT" ;;
    dns) unit="$DNS_UNIT" ;;
    # Обфускатор — основной и службы профилей одним журналом
    wgobf) unit="$WGOBF_UNIT"; for u in $(wgobf_presets); do unit+=" $(_wgobf_preset_unit "$u")"; done ;;
    bot) unit="$BOT_UNIT" ;;             web) file="$WEB_LOG" ;;
    antiscan) file="$ANTISCAN_LOG" ;;   vkblock) file="$VKBLOCK_LOG" ;;
    rublock) file="$RUBLOCK_LOG" ;;
    rudirect) file="$RUDIRECT_LOG" ;;   tunfail) file="$TUNFAIL_LOG" ;;
    *) _api_usage "log manager|install|module|expire|cascade|warp-health|dns-health|usque|awg|warp|xray|xray-routing|tun2socks|exits|dns|wgobf|bot|web|antiscan|vkblock|rublock|rudirect|tunfail [строк]"; return ;;
  esac
  if [[ -n "$file" ]]; then
    [[ -f "$file" ]] || { info "Журнала $file нет"; return 0; }
    tail -n "$n" "$file"
  else
    # Несколько служб (Xray и его маршруты) — одним журналом, по времени
    for u in $unit; do units+=(-u "$u"); done
    journalctl "${units[@]}" -n "$n" --no-pager 2>/dev/null || { info "Журнал $unit недоступен"; return 0; }
  fi
}

# ── Фоновые задачи ────────────────────────────────────────
_api_job_unit() { echo "awg2-job-$1"; }

_api_job_start() {
  local id dir unit envs=()
  (( $# )) || { _api_usage "job start КОМАНДА [аргументы]"; return; }
  [[ "$1" == job ]] && { err "Задача не запускает задачи"; return 2; }
  mkdir -p "$API_JOBS" && chmod 700 "$API_JOBS"
  # Старые завершённые задачи — через 3 дня
  find "$API_JOBS" -mindepth 1 -maxdepth 1 -type d -mtime +3 -exec rm -rf {} + 2>/dev/null || true
  id="$(date +%Y%m%d-%H%M%S)-$(printf '%04x' $((RANDOM % 65536)))"
  dir="$API_JOBS/$id"
  mkdir -m 700 "$dir" || return 1
  printf '%s\0' "$@" > "$dir/cmd"
  if _api_wants_stdin "$@"; then _api_stdin; cp "$API_IN" "$dir/stdin"; fi
  : > "$dir/log"
  unit=$(_api_job_unit "$id")
  { _kv id "$id"; _kv cmd "$(_api_shown "$@")"; _kv started:n "$(date +%s)"; _kv unit "$unit"
    _kv cancel:b "$(_b _api_job_cancellable "$@")"; } | py json-kv > "$dir/meta.json"
  [[ -n "${AWG2_UPDATE_CHANNEL:-}" ]] && envs+=("--setenv=AWG2_UPDATE_CHANNEL=$AWG2_UPDATE_CHANNEL")
  if command -v systemd-run &>/dev/null \
     && systemd-run --unit="$unit" --collect --quiet --description="awg2: $(_api_shown "$@")" ${envs[@]+"${envs[@]}"} \
          "$API_SELF" api job run "$id" &>/dev/null; then
    :
  else
    # Без systemd (контейнер) — отдельной сессией, чтобы пережить вызвавшего
    setsid "$API_SELF" api job run "$id" </dev/null &>/dev/null 8>&- &
    echo "$!" > "$dir/pid"
  fi
  { _kv id "$id"; _kv unit "$unit"; _kv cancel:b "$(_b _api_job_cancellable "$@")"; } | api_obj
  ok "Задача $id: $(_api_shown "$@")"
}

# Задачи, которые можно прервать без вреда: поиск и диагностика ничего не
# меняют, пока ищут (найденное применяется одним коротким шагом в конце).
# Установку, обновление, сборку модуля посреди работы не рвём.
_api_job_cancellable() {
  case "${1:-} ${2:-}" in
    "warp endpoint"|"warp obfs"|"diag domains"|"diag sniff"|"xray diag") return 0 ;;
  esac
  return 1
}

# Отменить задачу: весь её процесс с детьми (warpscout, tcpdump) — юнит
# systemd или группа процессов setsid. Итог — «Отменено», если она не
# успела закончиться сама.
_api_job_stop() {
  local id="$1" dir="$API_JOBS/$1" args=() pid i
  [[ "$id" =~ ^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$ && -d "$dir" ]] || { err "Задачи ${id:-?} нет"; return 1; }
  [[ -f "$dir/result.json" ]] || ! _api_job_active "$id" || {
    mapfile -d '' -t args < "$dir/cmd" 2>/dev/null
    _api_job_cancellable ${args[@]+"${args[@]}"} || { err "Эту задачу не прервать без вреда — дождись конца"; return 1; }
    if [[ -f "$dir/pid" ]]; then
      pid=$(cat "$dir/pid")
      kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
    else
      systemctl stop "$(_api_job_unit "$id")" 2>/dev/null
    fi
    for i in 1 2 3 4 5 6 7 8 9 10; do _api_job_active "$id" || break; sleep 0.5; done
    _api_job_active "$id" && [[ -f "$dir/pid" ]] && kill -KILL -- "-$pid" 2>/dev/null
    if [[ ! -f "$dir/result.json" ]]; then
      echo "  ▲ Отменено" >> "$dir/log"
      printf '%s\n' '{"ok": false, "rc": 130, "data": null, "log": "", "error": "Отменено"}' | write_file "$dir/result.json" 600
    fi
    ok "Задача $id отменена"
    return 0
  }
  info "Задача $id уже закончилась"
}

_api_job_active() {  # id → 0, если задача ещё выполняется
  local pid
  if [[ -f "$API_JOBS/$1/pid" ]]; then
    # Не просто kill -0: после перезагрузки PID может достаться чужому процессу,
    # и задача числилась бы «идёт» вечно.
    pid=$(cat "$API_JOBS/$1/pid")
    [[ "$pid" =~ ^[0-9]+$ ]] && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q "api job run $1"
  else
    unit_active "$(_api_job_unit "$1")"
  fi
}

# Задача не запустилась (или убита до старта) — её stdin с паролем бэкапа не
# должен ждать общей чистки. Минута — на запуск юнита.
_api_jobs_forget_stdin() {
  local f id
  while IFS= read -r f; do
    id="${f%/stdin}"; id="${id##*/}"
    _api_job_active "$id" || rm -f "$f"
  done < <(find "$API_JOBS" -mindepth 2 -maxdepth 2 -name stdin -mmin +1 2>/dev/null)
}

_api_job() {
  local a="${1:-}" id="${2:-}" active=() d
  [[ "$a" == start || "$a" == status || "$a" == list ]] && _api_jobs_forget_stdin
  case "$a" in
    start) shift; _api_job_start "$@" ;;
    status)
      [[ "$id" =~ ^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$ && -d "$API_JOBS/$id" ]] || { err "Задачи ${id:-?} нет"; return 1; }
      py api-job-status "$API_JOBS/$id" "${3:-0}" "$(_b _api_job_active "$id")" > "$API_DATA" ;;
    list)
      for d in "$API_JOBS"/*/; do
        d="${d%/}"; d="${d##*/}"
        [[ -d "$API_JOBS/$d" ]] || continue
        [[ -f "$API_JOBS/$d/result.json" ]] || ! _api_job_active "$d" || active+=("$d")
      done
      py api-jobs "$API_JOBS" ${active[@]+"${active[@]}"} > "$API_DATA" ;;
    stop) _api_job_stop "$id" ;;
    *) _api_usage "job start КОМАНДА...|status ID [СМЕЩЕНИЕ]|list|stop ID" ;;
  esac
}

# ── Пакет ─────────────────────────────────────────────────
# Несколько читающих команд за один запуск: awg2 api batch КОМАНДА -- КОМАНДА...
# Запуск awg2 (разбор скрипта, обслуживание, Python для ответа) дороже самих
# сводок: на одноядерном VPS обзор из 8 отдельных вызовов ждал 4,6 с, из них
# 3,4 с — запуски. В пакете это раз на всех; команды идут параллельно, каждая
# в своей копии процесса — со своими данными, журналом и временными файлами.
# data — список ответов в том же виде, что у отдельных вызовов.
# Команды пакета — подряд в BATCH_ARGS, k-я — с BATCH_OFF[k], BATCH_LEN[k] слов
BATCH_ARGS=() BATCH_OFF=() BATCH_LEN=()
_api_batch_cmds() {
  local a i=0 start=0
  BATCH_ARGS=() BATCH_OFF=() BATCH_LEN=()
  for a in "$@" --; do
    if [[ "$a" == -- ]]; then
      (( i > start )) && { BATCH_OFF+=("$start"); BATCH_LEN+=("$(( i - start ))"); }
      start=$i
    else
      BATCH_ARGS+=("$a"); i=$(( i + 1 ))
    fi
  done
}

_api_batch_readonly() {  # пакет — без очереди, только если в нём одно чтение
  local k args=()
  _api_batch_cmds "$@"
  (( ${#BATCH_OFF[@]} )) || return 0     # пустой — подсказка сразу, очередь не нужна
  for k in "${!BATCH_OFF[@]}"; do
    args=("${BATCH_ARGS[@]:${BATCH_OFF[$k]}:${BATCH_LEN[$k]}}")
    [[ "${args[0]}" == batch ]] && return 1
    _api_readonly "${args[@]}" || return 1
  done
}

_api_batch() {
  local dir k n rc triples=() args=()
  _api_batch_cmds "$@"
  (( ${#BATCH_OFF[@]} )) || { _api_usage "batch КОМАНДА [аргументы] [-- КОМАНДА...]"; return; }
  _api_batch_readonly "$@" || { err "В пакете — только читающие команды"; return 2; }
  mktmp dir -d || return 1
  # Службы и метки конфига — один раз на все команды пакета; сводка и server
  # info вместе — и ядро с модулем (иначе обе считали бы его сами); статусы
  # Xray и WARP — и список клиентов
  local need=(markers) all=" ${BATCH_ARGS[*]} "
  [[ "$all" == *" status "* || "$all" == *" tunnels status "* || "$all" == *" exits status "* || "$all" == *" warp status "* ]] \
    && need+=(units)
  [[ "$all" == *" xray status "* || "$all" == *" warp status "* ]] && need+=(clients)
  [[ "$all" == *" status "* && "$all" == *" server info "* ]] && need+=(kernel)
  [[ "$all" == *" wgobf "* ]] && need+=(wgobf)
  _api_ro_prefetch "${need[@]}"
  for k in "${!BATCH_OFF[@]}"; do
    args=("${BATCH_ARGS[@]:${BATCH_OFF[$k]}:${BATCH_LEN[$k]}}")
    (
      _TMP_PATHS=(); trap _cleanup_tmp EXIT       # свои временные файлы — свои, общие не трогать
      API_DATA="$dir/$k.data"; : > "$API_DATA"
      exec >"$dir/$k.log" 2>&1
      api_dispatch "${args[@]}"
      echo "$?" > "$dir/$k.rc"
    ) &
  done
  wait
  for (( n = 0; n < ${#BATCH_OFF[@]}; n++ )); do
    rc=1; read -r rc 2>/dev/null < "$dir/$n.rc"
    triples+=("${rc:-1}" "$dir/$n.data" "$dir/$n.log")
  done
  # Список ответов собирает тот же Python, что и весь ответ (api-envelope)
  _api_defer batch-env "${triples[@]}" < /dev/null
}

# ── Где время у команды ───────────────────────────────────
# awg2 api profile КОМАНДА... — та же читающая команда под трассировкой bash;
# data: всё время, функции по времени (вместе с вложенными) и самые долгие
# шаги — только имя программы и функция, без аргументов (там бывают адреса и
# имена). Трассировка сама замедляет в 1,5–2 раза: важен порядок, не цифры
_api_profile() {
  local tr out rc t0
  (( $# )) || { _api_usage "profile КОМАНДА [аргументы]"; return; }
  [[ "$1" == profile || "$1" == batch ]] && { err "profile — одна команда"; return 2; }
  _api_readonly "$@" || { err "profile — только читающие команды"; return 2; }
  mktmp tr || return 1
  mktmp out || return 1
  t0=$EPOCHREALTIME
  (
    _TMP_PATHS=(); trap _cleanup_tmp EXIT
    API_DATA="$out"
    exec 9>"$tr" >/dev/null 2>&1
    BASH_XTRACEFD=9
    PS4='+${EPOCHREALTIME} ${FUNCNAME[*]}|'
    set -x
    api_dispatch "$@"
  )
  rc=$?
  py trace-profile "$tr" "$t0" "$EPOCHREALTIME" "$rc" > "$API_DATA"
}

# ── Диспетчер ─────────────────────────────────────────────
# Команды только для чтения идут мимо очереди: сводка не должна ждать,
# пока задача собирает модуль.
_api_readonly() {
  local a="${1:-}" b="${2:-}" c="${3:-}"
  [[ "$a" == batch ]] && { _api_batch_readonly "${@:2}"; return; }
  [[ "$a" == profile ]] && { [[ "$b" != profile && "$b" != batch ]] && _api_readonly "${@:2}"; return; }
  # Разделы, где всё — чтение (задача job start сама идёт через замок, когда запустится)
  case "$a" in status|version|help|mimicry|log|job|diag) return 0 ;; esac
  # Дальше — точные команды по словам, а не маски по строке: лишнее слово в
  # конце или слово с пробелом внутри («allow add X info») чтением не станут.
  # Пишущие подкоманды «читающих» разделов (bot proxy set, bot webapp port,
  # server params set — правят общие файлы) сюда не попадают — в очередь.
  [[ "$a $b" != *[[:space:]]*[[:space:]]* ]] || return 1
  # Подписки: список и «xray sub N [status]» — чтение
  if [[ "$a $b" == "xray sub" ]]; then
    [[ "$c" == list ]] && (( $# == 3 )) && return 0
    if [[ "$c" =~ ^[1-9]$ ]]; then (( $# == 3 )) || { (( $# == 4 )) && [[ "${4:-}" == status ]]; }; return; fi
  fi
  case "$a $b $c" in
    "server params "|"server params check"|"bot proxy get"|"bot proxy check"|"bot proxy candidates"|"bot webapp get"|\
    "tunnels fail "|"tunnels fail list"|"backup key "|"backup key status"|"xray sub "|"xray sub status"|\
    "xray observatory "|"xray observatory get") return 0 ;;
  esac
  case "$a $b" in
    "server info"|"module report"|"module tags"|"module check"|"module backups"|"clients "|"clients list"|\
    "client conf"|"traffic daily"|"traffic now"|"backup list"|"backup inspect"|"backup pack"|"tunnels "|"tunnels status"|\
    "tunnels clients"|"warp status"|"warp probe"|"warp countries"|"xray status"|"xray probe"|"xray diag"|"t2s status"|"exits status"|"cascade list"|\
    "cascade diag"|"dns status"|"wgobf status"|"wgobf clients"|"wgobf presets"|"update status"|"update check"|"update changelog"|\
    "bot status"|"cert "|"cert status"|"cert find"|"web status"|"antiscan status"|"amnezia "|"amnezia status"|\
    "amnezia scan"|"vkblock "|"vkblock status"|"rublock "|"rublock status"|"smtpblock "|"smtpblock status"|"entry "|"entry list"|"rudirect "|"rudirect status"|"diag route") return 0 ;;
  esac
  return 1
}

# Блокировку не взять (нет каталога, файла или ждали дольше wait) — отказ:
# без неё две меняющие команды пошли бы одновременно
_api_lock() {
  local wait="${API_LOCK_WAIT:-20}" holder
  mkdir -p "$STATE_DIR" || { err "Не удалось создать каталог блокировки API"; return 73; }
  chmod 700 "$STATE_DIR" 2>/dev/null || true
  exec 8>>"$API_LOCK" || { err "Не удалось открыть файл блокировки API"; return 73; }
  # Занято — сказать, чего ждём: задача иначе молча стоит на «запускаю…»,
  # пока не закончится прошлая (поиск WARP идёт минуты)
  if ! flock -n 8; then
    holder=$(cat "$API_LOCK.info" 2>/dev/null)
    (( wait > 5 )) && info "Жду, пока закончится другая операция${holder:+: $holder}..."
  fi
  if ! flock -w "$wait" 8; then
    exec 8>&-
    holder=$(cat "$API_LOCK.info" 2>/dev/null)
    err "Идёт другая операция${holder:+ ($holder)} — повтори, когда она закончится"
    return 75
  fi
  OP_LOCKED=1
  # Последняя команда видна только root: umask 022 сделал бы файл общим
  rm -f "$API_LOCK.info"
  ( umask 077; printf '%s\n' "$*" > "$API_LOCK.info" ) 2>/dev/null || true
}

api_dispatch() {
  local cmd="${1:-help}"
  shift || true
  case "$cmd" in
    # secret_stdin — секреты принимаются через stdin («-», _api_secret): бот и панель смотрят сюда
    version) { _kv version "$VERSION_SHOW"; _kv api:n "$API_VERSION"; _kv secret_stdin:b 1; _kv channel "$UPDATE_CHANNEL"
               _kv update "$(update_available || true)"; } | api_obj ;;
    status) _api_status ;;
    server) _api_server "$@" ;;
    module) _api_module "$@" ;;
    clients) _api_clients "$@" ;;
    client) _api_client "$@" ;;
    mimicry) _api_mimicry ;;
    traffic) _api_traffic "$@" ;;
    diag) _api_diag "$@" ;;
    backup) _api_backup "$@" ;;
    tunnels) _api_tunnels "$@" ;;
    warp) _api_warp "$@" ;;
    xray) _api_xray "$@" ;;
    t2s) _api_t2s "$@" ;;
    exits) _api_exits "$@" ;;
    cascade) _api_cascade "$@" ;;
    entry) _api_entry "$@" ;;
    rudirect) _api_rudirect "$@" ;;
    dns) _api_dns "$@" ;;
    wgobf) _api_wgobf "$@" ;;
    update) _api_update "$@" ;;
    bot) _api_bot "$@" ;;
    cert) _api_cert "$@" ;;
    web) _api_web "$@" ;;
    antiscan) _api_antiscan "$@" ;;
    vkblock) _api_vkblock "$@" ;;
    rublock) _api_rublock "$@" ;;
    smtpblock) _api_smtpblock "$@" ;;
    amnezia) _api_amnezia "$@" ;;
    country) _api_country "$@" ;;
    uninstall) _api_uninstall "$@" ;;
    log) _api_log "$@" ;;
    job) _api_job "$@" ;;
    batch) _api_batch "$@" ;;
    profile) _api_profile "$@" ;;
    help)
      echo "Разделы: status server module clients client mimicry traffic diag backup tunnels warp xray t2s"
      echo "         exits cascade entry dns wgobf update bot cert web antiscan vkblock rublock smtpblock rudirect amnezia country uninstall log job version"
      echo "Подсказка по разделу: awg2 api РАЗДЕЛ" ;;
    *) err "Неизвестная команда: $cmd — awg2 api help"; return 2 ;;
  esac
}

# Подготовка задачи: команда, stdin и журнал — из её каталога.
_api_job_prepare() {
  local dir="$API_JOBS/${1:-}"
  [[ "${1:-}" =~ ^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$ && -f "$dir/cmd" ]] || return 1
  mapfile -d '' -t API_ARGS < "$dir/cmd"
  # stdin задачи (там бывает пароль бэкапа) — один раз: прочитан и удалён
  [[ -f "$dir/stdin" ]] && cp "$dir/stdin" "$API_IN" && rm -f "$dir/stdin"
  API_STDIN_READ=1
  API_LOG="$dir/log"
  API_RESULT="$dir/result.json"
  API_LOCK_WAIT=3600
}

# Команда для журнала, очереди и описания юнита: у разделов, где аргументом
# бывает секрет (ссылка выхода, пароль прокси, ключ WARP+), — только два слова.
_api_shown() {  # команда [аргументы]
  case "$1 ${2:-}" in
    "server params"*) echo "server params ${3:-}" ;;
    clients*|client*|server*|module*|backup*|tunnels*|traffic*|entry*|cascade*|update*|antiscan*|vkblock*|\
      rublock*|smtpblock*|rudirect*|uninstall*|amnezia*|dns*|country*|"xray sub"|"xray check") echo "$*" ;;
    *) echo "$1${2:+ $2}" ;;
  esac
}

api_main() {
  local rc=0 envelope shown
  AUTO_MODE=1 API_MODE=1
  API_SELF=$(readlink -f "$0")
  API_JOBS="$STATE_DIR/jobs" API_LOCK="$STATE_DIR/api.lock"
  if ! command -v python3 &>/dev/null; then
    echo '{"ok": false, "rc": 1, "data": null, "log": "", "error": "нет python3"}'
    return 1
  fi
  mktmp API_DATA && mktmp API_IN || { echo '{"ok": false, "rc": 1, "data": null, "log": "", "error": "mktemp"}'; return 1; }
  if [[ "${1:-}" == job && "${2:-}" == run ]]; then
    _api_job_prepare "${3:-}" || { echo '{"ok": false, "rc": 2, "data": null, "log": "", "error": "нет такой задачи"}'; return 2; }
  else
    mktmp API_LOG || return 1
    API_ARGS=("$@")
  fi

  # 3 — настоящий stdout для ответа, 4 — настоящий stdin для _api_stdin
  exec 3>&1 4<&0 >>"$API_LOG" 2>&1 </dev/null
  update_channel_init
  if [[ "${API_ARGS[0]:-} ${API_ARGS[1]:-}" =~ ^job\ (status|list|stop)$ ]]; then
    # Опрос задачи — раз в полторы секунды, пока она идёт: без обслуживания
    # (служебные скрипты, сторожа). Иначе сразу после обновления awg2 каждый
    # опрос перегенерировал бы скрипты, и шкала стояла бы до самого конца
    api_dispatch "${API_ARGS[@]}" || rc=$?
  elif ! need_cmds curl:curl iptables:iptables ip:iproute2 ss:iproute2 >/dev/null; then
    err "Не удалось поставить базовые пакеты (curl, iptables, iproute2)"; rc=1
  else
    helpers_refresh || true
    expire_watchdog || true
    antiscan_watchdog || true
    vkblock_watchdog || true
    rublock_watchdog || true
    smtpblock_watchdog || true
    kfix_watchdog || true
    xray_sub_watchdog || true
    rudirect_watchdog || true
    tunfail_watchdog || true
    if _api_readonly "${API_ARGS[@]}"; then
      API_RO=1
      api_dispatch "${API_ARGS[@]}" || rc=$?
    else
      shown=$(_api_shown "${API_ARGS[@]}")
      _api_lock "$shown" || rc=$?
      (( rc )) || { api_dispatch "${API_ARGS[@]}" || rc=$?; }
      log_info "api: $shown → $rc"
    fi
  fi
  exec 1>&3 3>&- 4<&-

  envelope=$(py api-envelope "$rc" "$API_DATA" "$API_LOG")
  if [[ -n "$API_RESULT" ]]; then
    printf '%s\n' "$envelope" | write_file "$API_RESULT" 600
  else
    printf '%s\n' "$envelope"
  fi
  return "$rc"
}
