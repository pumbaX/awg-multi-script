# Бэкапы в ~/awg_backup (домашний каталог того, кто запустил sudo):
#   awg2_backup_<время>/        — полный: сервер, клиенты, WARP, WG + обфускатор,
#                                 настройки туннелей (tunnels.tar.gz);
#   auto_<причина>_<время>.tar.gz — перед опасными операциями: сервер и клиенты.

# Настройки туннелей: сами туннели при восстановлении не включаются.
_BACKUP_TUNNEL_PATHS=()
_backup_tunnel_paths() {
  local p
  _BACKUP_TUNNEL_PATHS=()
  for p in "$XRAY_DIR" "$EXITS_STATE" "$EXITS_PEERS" "$EXITS_PEERS.wgobf" "$CASCADE_RULES" "$T2S_CONF" "$T2S_PEERS" "$T2S_PEERS.wgobf" "$DNS_PROXY_CONF" \
           "$EXITS_DIR"/awg-exit-*.conf "$RUDIRECT_USER"/direct.list "$RUDIRECT_USER"/tunnel.list "$TUNFAIL_CONF"; do
    [[ -e "$p" ]] && _BACKUP_TUNNEL_PATHS+=("${p#/}")
  done
  return 0
}

# Код 1 у tar — «файл изменился, пока читался»: архив при этом целый.
_tar_ok() { local rc=0; tar "$@" 2>/dev/null || rc=$?; (( rc <= 1 )); }

# Копия файла или каталога в бэкап. Права и владельца сохранить нельзя (сетевой
# диск) — важно содержимое.
_bk_cp() { cp -aT "$1" "$2" 2>/dev/null || cp -RT "$1" "$2"; }

# Бэкапа перед удалением нет: в меню — только с явного согласия, боту и
# панели — отказ, пока он не запишется.
_without_backup() {
  err "Бэкап не записан — проверь место на диске: df -h $BACKUP_DIR"
  if (( ! AUTO_MODE )); then
    read_confirm "${R}  Продолжить БЕЗ бэкапа — ключи не вернуть? (введи yes): ${N}" && return 0
  fi
  err "Ничего не изменено"
  return 1
}

# Имя архива — в AUTO_BACKUP; хранятся 10 последних на каждую причину.
AUTO_BACKUP=""
auto_backup() {  # причина
  local files=() arch f
  AUTO_BACKUP=""
  [[ -f "$SERVER_CONF" ]] || return 0
  mkdir -p "$BACKUP_DIR" || return 1
  chmod 700 "$BACKUP_DIR" || true
  arch="$BACKUP_DIR/auto_${1:-operation}_$(date +%Y%m%d_%H%M%S).tar.gz"
  files=("${SERVER_CONF#/}")
  while IFS= read -r f; do files+=("${f#/}"); done < <(client_files)
  # Обрезок (кончилось место) не оставлять: в списке он выглядел бы бэкапом
  _tar_ok -czf "$arch" -C / "${files[@]}" || { rm -f "$arch"; return 1; }
  chmod 600 "$arch"
  AUTO_BACKUP="${arch##*/}"
  _keep_last 10 "$BACKUP_DIR/auto_${1:-operation}"_[0-9]*.tar.gz
  info "Авто-бэкап: ${arch##*/}"
}

do_backup() { backup_create; }

# Полный бэкап → каталог в BACKUP_PATH; с «archive» ещё и .tar.gz рядом (для бота).
# «archive auto [N]» — автобэкап бота по расписанию: только архив
# awg2_backup_<время>_auto.tar.gz, из таких хранятся N последних (по умолчанию 7).
BACKUP_PATH=""
backup_create() {
  local ts dir f auto=0 keep=7
  if [[ "${2:-}" == auto ]]; then
    auto=1
    [[ "${3:-}" =~ ^[0-9]{1,3}$ ]] && (( 10#$3 >= 1 )) && keep=$((10#$3))
  fi
  # Имя — по секундам: второй бэкап в ту же секунду писал бы в тот же архив
  while :; do
    ts=$(date +%Y%m%d_%H%M%S)
    dir="$BACKUP_DIR/awg2_backup_$ts"
    (( auto )) && dir+="_auto"
    [[ -e "$dir" || -e "$dir.tar.gz" ]] || break
    sleep 1
  done
  # Записалось не всё — это не бэкап: каталог убирается, вызвавший не
  # продолжит удаление
  if ! _backup_fill "$dir" "$ts"; then
    rm -rf "$dir"
    err "Бэкап не записан — проверь место на диске: df -h $BACKUP_DIR"
    return 1
  fi
  BACKUP_PATH="$dir"
  if [[ "${1:-}" == archive ]]; then
    # Архив не записался (кончилось место) — обрезок не оставлять: в нём
    # приватные ключи, а среди автобэкапов он вытеснил бы целые при ротации
    if ! (umask 077 && tar -czf "$dir.tar.gz" -C "$BACKUP_DIR" "${dir##*/}"); then
      rm -f "$dir.tar.gz"
      (( auto )) && rm -rf "$dir"
      err "Архив бэкапа не записан — проверь место на диске: df -h $BACKUP_DIR"
      return 1
    fi
    chmod 600 "$dir.tar.gz"
    BACKUP_PATH="$dir.tar.gz"
  fi
  if (( auto )) && [[ "$BACKUP_PATH" == *.tar.gz ]]; then
    rm -rf "$dir"
    find "$BACKUP_DIR" -maxdepth 1 -type f -name 'awg2_backup_*_auto.tar.gz' -printf '%f\n' 2>/dev/null \
      | sort -r | tail -n +$((keep + 1)) | while IFS= read -r f; do rm -f "${BACKUP_DIR:?}/$f"; done
  fi
  success_box "Бэкап: $BACKUP_PATH"
  log_info "бэкап: $BACKUP_PATH"
}

_backup_fill() {  # каталог время
  local dir="$1" ts="$2" n=0 f
  mkdir -p "$dir" || return 1
  chmod 700 "$BACKUP_DIR" "$dir" || true
  if [[ -f "$SERVER_CONF" ]]; then
    _bk_cp "$SERVER_CONF" "$dir/awg0.conf" || return 1
    n=$((n + 1)); ok "Сервер: awg0.conf"
  else warn "Серверного конфига нет"; fi
  while IFS= read -r f; do _bk_cp "$f" "$dir/${f##*/}" || return 1; n=$((n + 1)); done < <(client_files)
  # Счётчики трафика: без них на новом сервере лимит «всего» начинался с нуля
  if [[ -f "$TRAFFIC_DB" ]]; then
    _traffic_flush
    _bk_cp "$TRAFFIC_DB" "$dir/traffic.json" || return 1
  fi
  (( n > 1 )) && ok "Клиентов: $((n - 1))"
  iface_up && awg show "$AWG_IF" > "$dir/awg_show_dump.txt" 2>/dev/null
  # WARP: перерегистрация упирается в лимиты Cloudflare — аккаунт бережём
  if [[ -d "$WARP_DIR" ]]; then
    mkdir -p "$dir/warp" && _bk_cp "$WARP_DIR" "$dir/warp/wgcf" || return 1
    ok "WARP (wg): аккаунт"
    [[ ! -f "$WARP_CONF" ]] || _bk_cp "$WARP_CONF" "$dir/warp/warp0.conf" || return 1
  fi
  if [[ -f "$USQUE_CONF" ]]; then
    mkdir -p "$dir/warp/usque" && _bk_cp "$USQUE_CONF" "$dir/warp/usque/config.json" || return 1
    ok "WARP (usque): регистрация"
  fi
  if wgobf_installed; then
    mkdir -p "$dir/wgobf" && _bk_cp "$WGOBF_DIR" "$dir/wgobf/etc" \
      && _bk_cp "$WGOBF_WG_CONF" "$dir/wgobf/$WGOBF_IF.conf" || return 1
    [[ ! -d "$WGOBF_CLIENTS" ]] || _bk_cp "$WGOBF_CLIENTS" "$dir/wgobf/clients" || return 1
    ok "WG + обфускатор"
  fi
  _backup_tunnel_paths
  if (( ${#_BACKUP_TUNNEL_PATHS[@]} )); then
    _tar_ok -czf "$dir/tunnels.tar.gz" -C / "${_BACKUP_TUNNEL_PATHS[@]}" || return 1
    ok "Настройки туннелей"
  fi
  [[ -f "$LOG_FILE" ]] && cp -a "$LOG_FILE" "$dir/awg-manager.log"
  {
    echo "timestamp=$ts"
    echo "server_conf=$SERVER_CONF"
    echo "backed_files=$n"
    echo "awg_version=$(server_proto 2>/dev/null)"
    echo "warp_backend=$(warp_backend)"
    echo "toolza=$VERSION"
    echo "hostname=$(hostname)"
  } > "$dir/backup_meta.txt" || return 1
  chmod -R go-rwx "$dir" || true
}

_restore_list() {  # → строки «путь» (новые сверху)
  find "$BACKUP_DIR" -maxdepth 1 \( -type d -name 'awg2_backup_*' -o -type f \( -name '*.tar.gz' -o -name '*.tar.gz.enc' \) \) \
    -printf '%T@ %p\n' 2>/dev/null | sort -rn | cut -d' ' -f2-
}

# ── Пароль бэкапов ────────────────────────────────────────
# Файлы бэкапа, которые уходят с сервера (в чат бота, автобэкап, скачивание в
# панели), шифруются: AES-256-CBC, ключ из пароля — PBKDF2-SHA256. Формат —
# обычный «openssl enc»: файл открывается на любом компьютере с openssl. Бэкапы
# в ~/awg_backup остаются как есть: они и так только у root. Пароль лежит на
# сервере (иначе не зашифровать автобэкап) — защищает копии вне сервера.
# Пароль никогда не идёт аргументом команды (его видно в ps): только файлом.
backup_key_on() { [[ -s "$BACKUP_KEY" ]]; }

_backup_openssl() {  # [-d] из в файл_пароля
  local d=()
  [[ "$1" == -d ]] && { d=(-d); shift; }
  openssl enc ${d[@]+"${d[@]}"} -aes-256-cbc -pbkdf2 -iter "$BACKUP_ENC_ITER" -md sha256 -salt \
    -in "$1" -out "$2" -pass "file:$3" 2>/dev/null
}

# Зашифрован ли файл: «openssl enc -salt» пишет в начало «Salted__»
# (нули из заголовка gzip убираются: иначе bash ругается на них в $(...))
backup_encrypted() { [[ -f "$1" && "$(head -c 8 "$1" 2>/dev/null | tr -d '\0')" == Salted__ ]]; }

# Расшифровать и проверить: битый файл и неверный пароль — не архив
_backup_decrypt() {  # из в файл_пароля
  [[ -s "$3" ]] || return 1
  if _backup_openssl -d "$1" "$2" "$3" && gzip -t "$2" 2>/dev/null; then return 0; fi
  rm -f "$2"
  return 1
}

# Пароль — первой строкой stdin: 8–128 символов, латиница, цифры, знаки
# (так он одинаково вводится на любом компьютере), без пробелов по краям
# (Telegram их обрезает).
backup_key_set() {
  local pw="" re='^[[:graph:]]([[:print:]]*[[:graph:]])?$' good=0
  IFS= read -r pw || [[ -n "$pw" ]] || { err "Пароль не передан"; return 1; }
  pw="${pw%$'\r'}"
  # Классы символов — в локали C (только ASCII); проверка — без запуска
  # других программ: пароль не должен попасть в их аргументы
  ( LC_ALL=C; [[ "$pw" =~ $re ]] ) && good=1
  if (( ${#pw} < 8 || ${#pw} > 128 )); then err "Пароль — от 8 до 128 символов"; return 1; fi
  (( good )) || { err "В пароле — только латиница, цифры и знаки, без пробелов по краям"; return 1; }
  need_cmds openssl:openssl || return 1
  mkdir -p "$STATE_DIR" && chmod 700 "$STATE_DIR"
  printf '%s\n' "$pw" | write_file "$BACKUP_KEY" 600 || { err "Пароль не записан"; return 1; }
  log_info "бэкапы: пароль задан"
  ok "Пароль задан: файлы бэкапов, которые уходят с сервера, теперь зашифрованы. Запиши его — без него их не открыть"
}

backup_key_clear() {
  rm -f "$BACKUP_KEY"
  log_info "бэкапы: пароль убран"
  ok "Пароль убран: файлы бэкапов уходят с сервера без шифрования"
}

# Бэкап из списка — на выдачу (бот, панель): каталог полного — в tar.gz, с
# паролем — зашифрован. Отдельный файл в BACKUP_OUT: забравший удаляет его,
# забытые старше часа удаляются здесь же. Выдаётся только бэкап из списка —
# иначе это чтение любого файла сервера.
PACK_PATH="" PACK_ENC=0
backup_pack() {  # путь
  local src="$1" p found=0 out name
  PACK_PATH="" PACK_ENC=0
  while IFS= read -r p; do [[ "$p" == "$src" ]] && { found=1; break; }; done < <(_restore_list)
  (( found )) || { err "Такого бэкапа нет: ${src##*/}"; return 1; }
  mkdir -p "$BACKUP_OUT" && chmod 700 "$BACKUP_OUT" || return 1
  find "$BACKUP_OUT" -mindepth 1 -maxdepth 1 -mmin +60 -exec rm -rf {} + 2>/dev/null || true
  out=$(mktemp -d "$BACKUP_OUT/XXXXXX") || { err "Нет места для файла бэкапа"; return 1; }
  name="${src##*/}"
  if [[ -d "$src" ]]; then
    name+=".tar.gz"
    (umask 077 && tar -czf "$out/$name" -C "${src%/*}" "${src##*/}") \
      || { rm -rf "$out"; err "Архив бэкапа не записан — проверь место на диске"; return 1; }
  else
    cp "$src" "$out/$name" || { rm -rf "$out"; err "Бэкап не скопирован — проверь место на диске"; return 1; }
  fi
  chmod 600 "$out/$name"
  if backup_encrypted "$out/$name"; then
    PACK_ENC=1
  elif backup_key_on; then
    need_cmds openssl:openssl || { rm -rf "$out"; return 1; }
    if ! _backup_openssl "$out/$name" "$out/$name.enc" "$BACKUP_KEY"; then
      rm -rf "$out"; err "Бэкап не зашифрован — файл не выдан"; return 1
    fi
    rm -f "$out/$name"
    name+=".enc"; PACK_ENC=1
    chmod 600 "$out/$name"
  fi
  PACK_PATH="$out/$name"
}

# Каталог с awg0.conf из любого бэкапа: каталог полного бэкапа, его архив,
# авто-бэкап (пути от корня) или архив бота прежних версий (awg0.conf + clients/).
# Зашифрованный — пароль из файла RESTORE_PASS (присланный), затем свой; не
# подошёл — код 4.
RESTORE_SRC="" RESTORE_PASS=""
_restore_prepare() {
  local src="$1" tmp d
  RESTORE_SRC=""
  if [[ -d "$src" ]]; then
    [[ -f "$src/awg0.conf" ]] || { err "В бэкапе нет awg0.conf"; return 1; }
    RESTORE_SRC="$src"; return 0
  fi
  [[ -f "$src" ]] || { err "Нет файла $src"; return 1; }
  mktmp tmp -d || return 1
  if backup_encrypted "$src"; then
    need_cmds openssl:openssl || return 1
    if [[ -n "$RESTORE_PASS" ]] && _backup_decrypt "$src" "$tmp/dec.tar.gz" "$RESTORE_PASS"; then :
    elif backup_key_on && _backup_decrypt "$src" "$tmp/dec.tar.gz" "$BACKUP_KEY"; then :
    elif [[ -n "$RESTORE_PASS" ]]; then err "Пароль не подходит к бэкапу (или файл повреждён)"; return 4
    else err "Бэкап зашифрован — нужен пароль"; return 4; fi
    src="$tmp/dec.tar.gz"
  fi
  py safe-untar "$src" "$tmp/x" || { err "Архив не распаковался"; return 1; }
  if [[ -f "$tmp/x/awg0.conf" ]]; then d="$tmp/x"
  elif [[ -f "$tmp/x$SERVER_CONF" ]]; then d="$tmp/x"; cp -a "$tmp/x$SERVER_CONF" "$d/awg0.conf"
  else d=$(find "$tmp/x" -mindepth 2 -maxdepth 2 -name awg0.conf -printf '%h\n' | head -1); fi
  [[ -n "$d" && -f "$d/awg0.conf" ]] || { err "В архиве нет awg0.conf — это не бэкап awg2"; return 1; }
  # Клиенты у разных форматов лежат по-разному — собираем рядом с awg0.conf
  find "$tmp/x" -name '*_awg[23].conf' ! -path "$d/*_awg[23].conf" -exec cp -a {} "$d/" \;
  RESTORE_SRC="$d"
}

_restore_awg_files() {  # каталог бэкапа, проверенный awg0.conf
  local src="$1" f keep bad=0
  write_file "$SERVER_CONF" 600 < "$2" || { err "$SERVER_CONF не записан"; return 1; }
  # Конфиги клиентов, которых нет в восстановленном awg0.conf, иначе остаются
  # сиротами: видны в «Показать конфиг», занимают имя и попадают в архив.
  # Конфиги пиров, которые в awg0 есть, не трогаем: бэкап мог прийти без них.
  # awg0.conf не разобрался — не трогаем ничего: пустой список стёр бы всех.
  if keep=$(clients_tsv | cut -f1 | tr '\n' ' '); then
    keep=" $keep "
    for f in "$CLIENT_DIR"/*_awg[23].conf; do
      [[ -f "$f" && "$keep" != *" $(client_name_of "$f") "* ]] && rm -f "$f"
    done
  else
    warn "awg0.conf из бэкапа не разобран — конфиги клиентов на сервере не трогаю"
  fi
  while IFS= read -r -d '' f; do
    rm -f "$CLIENT_DIR/$(client_name_of "$f")"_awg[23].conf
    install -m 600 "$f" "$CLIENT_DIR/${f##*/}" || bad=1
  done < <(find "$src" -maxdepth 1 -name '*_awg[23].conf' -print0)
  (( ! bad )) || { err "Конфиги клиентов записаны не все — проверь место на диске"; return 1; }
}

_restore_warp() {  # каталог бэкапа
  local src="$1/warp" be f
  [[ -d "$src" ]] || return 0
  # Работающий туннель — выключить: без состояния он жил бы на старых
  # настройках до перезагрузки, а после неё клиенты молча пошли бы напрямую
  # (и упавший: «блокировать» держало бы его клиентов без интернета)
  { warp_is_up || [[ -f "$WARP_STATE" ]]; } && warp_down quiet >/dev/null
  if [[ -d "$src/wgcf" ]]; then
    # Только данные аккаунта: в каталоге лежит и скрипт автозапуска, который
    # служба выполняет от root, — его Тулза пишет сама, из бэкапа не берём.
    # Состояние «включён» тоже не переносим — туннель включают руками.
    mkdir -p "$WARP_DIR" && chmod 700 "$WARP_DIR"
    for f in "$WARP_ACCOUNT" "$WARP_PROFILE" "$WARP_PEERS" "$WARP_PEERS.wgobf" "$WARP_DIR/account_type"; do
      [[ -f "$src/wgcf/${f##*/}" ]] && install -D -m 600 "$src/wgcf/${f##*/}" "$f"
    done
    rm -f "$WARP_STATE" "$WARP_STATE.failed"
    ok "WARP (wg): аккаунт"
  fi
  [[ -f "$src/warp0.conf" ]] && install -D -m 600 "$src/warp0.conf" "$WARP_CONF"
  if [[ -f "$src/usque/config.json" ]]; then
    install -D -m 600 "$src/usque/config.json" "$USQUE_CONF" && chmod 700 "$USQUE_DIR" && ok "WARP (usque): регистрация"
  fi
  be=$(sed -n 's/^warp_backend=//p' "$1/backup_meta.txt" 2>/dev/null)
  [[ "$be" == wg || "$be" == usque ]] && echo "$be" | write_file "$WARP_BACKEND_FILE" 644
  info "WARP восстановлен выключенным — включи его в меню туннелей"
}

# Настройки туннелей. Бэкап мог прийти чужой (присланный в бота), поэтому
# архив не распаковывается в / — иначе он переписал бы любой файл системы.
# Он идёт во временный каталог, а на место ложатся только файлы, которые
# кладёт в бэкап сама Тулза, и с проверкой: конфиги exit-нод — без хуков,
# правила каскада и адрес tun2socks — по формату, конфиг dnscrypt-proxy —
# шаблон Тулзы, из бэкапа берутся только имена резолверов.
_restore_tunnels() {  # каталог бэкапа
  local arch="$1/tunnels.tar.gz" x f n names why
  [[ -f "$arch" ]] || return 0
  mktmp x -d || return 1
  py safe-untar "$arch" "$x" || { warn "Настройки туннелей не распаковались"; return 0; }
  # Работающие — выключить до замены настроек (как WARP выше)
  { xray_is_up || [[ -f "$XRAY_STATE" ]]; } && xray_down quiet >/dev/null
  { exits_is_up || rt_tunnel_on "$EXITS_TABLE"; } && exits_down quiet >/dev/null
  t2s_is_up && t2s_down quiet >/dev/null
  if [[ -f "$x$XRAY_CONF" ]]; then
    # Xray работает от root: из чужого конфига — только выходы и маршруты,
    # входы (SOCKS на 0.0.0.0, API) и журналы Тулза пишет сама
    if n=$(py xray-restore-clean "$x$XRAY_CONF" 2>/dev/null); then
      install -D -m 600 "$x$XRAY_CONF" "$XRAY_CONF"
      [[ -n "$n" ]] && warn "Из конфига Xray бэкапа убрано: $n"
      _restore_xray_subs "$x$XRAY_DIR"
    else warn "Конфиг Xray из бэкапа не разобран — пропущен"; fi
  fi
  for f in "$XRAY_PEERS" "$XRAY_PEERS.wgobf" "$T2S_PEERS" "$T2S_PEERS.wgobf" "$EXITS_STATE" "$EXITS_PEERS" "$EXITS_PEERS.wgobf"; do
    [[ -f "$x$f" ]] && install -D -m 600 "$x$f" "$f"
  done
  for f in "$x$EXITS_DIR"/awg-exit-*.conf; do
    [[ -f "$f" ]] || continue
    n="${f##*/awg-exit-}"; n="${n%.conf}"
    [[ "$n" =~ ^[A-Za-z0-9_]{1,6}$ ]] || { warn "Пропущен конфиг exit-ноды: ${f##*/}"; continue; }
    why=$(py exit-conf-fix "$f" 2>&1) || { warn "Exit-нода $n из бэкапа пропущена: ${why##*$'\n'}"; continue; }
    install -m 600 "$f" "$EXITS_DIR/awg-exit-$n.conf"
  done
  [[ -f "$x$CASCADE_RULES" ]] && _restore_cascade_rules "$x$CASCADE_RULES"
  if [[ -f "$x$T2S_CONF" ]]; then
    n=$(t2s_proxy_norm "$(head -1 "$x$T2S_CONF")")
    t2s_proxy_valid "$n" && echo "$n" | write_file "$T2S_CONF" 600
  fi
  if [[ -f "$x$DNS_PROXY_CONF" ]]; then
    names=$(sed -n 's/^server_names[[:space:]]*=[[:space:]]*//p' "$x$DNS_PROXY_CONF" | tr -d "[]'\"" | head -1)
    _dns_write_conf
    [[ -n "$names" ]] && { _dns_upstream_write "$names" || warn "Резолверы DNS из бэкапа не приняты — стоят по умолчанию"; }
  fi
  # Свои списки «РФ напрямую» и режимы «если туннель упал» — построчно, с проверкой
  for n in direct tunnel; do
    [[ -f "$x$RUDIRECT_USER/$n.list" ]] || continue
    while IFS= read -r f; do _rud_entry_norm "$f"; done < <(grep -vE '^[[:space:]]*(#|$)' "$x$RUDIRECT_USER/$n.list") \
      | sort -u | head -n "$RUDIRECT_USER_MAX" | write_file "$RUDIRECT_USER/$n.list" 600
  done
  if [[ -f "$x$TUNFAIL_CONF" ]]; then
    grep -xE '(warp|xray|t2s|exits)=block' "$x$TUNFAIL_CONF" | sort -u | write_file "$TUNFAIL_CONF" 644
    [[ -s "$TUNFAIL_CONF" ]] || rm -f "$TUNFAIL_CONF"
    _tunfail_units || true
  fi
  rudirect_on && { _rudirect_emit && "$RUDIRECT_SCRIPT" apply; } &>/dev/null
  rm -f "$XRAY_STATE"
  [[ -f "$EXITS_STATE" ]] && exits_state_set state inactive
  for n in $(exits_nodes); do systemctl enable --now "awg-quick@awg-exit-$n" &>/dev/null || warn "Нода $n не поднялась"; done
  (( $(cascade_count) )) && { _cascade_persist; systemctl restart awg-cascade.service &>/dev/null; }
  ok "Настройки туннелей восстановлены; маршрутизация клиентов выключена"
}

# Подписки Xray: без них серверы из бэкапа больше не обновлялись бы. Файл мог
# прийти чужим — берутся только известные ключи и каждый с проверкой.
_restore_xray_subs() {  # каталог Xray из бэкапа
  local n sfx f k v ins kv was="$XSUB_ID" hin hout got=0
  mktmp hin && mktmp hout || return 1
  for n in 1 2 3 4 5 6 7 8 9; do
    sfx=""; [[ "$n" == 1 ]] || sfx=$n
    f="$1/sub$sfx.conf"
    v=$(sed -n 's/^URL=//p' "$f" 2>/dev/null | tail -1)
    [[ -n "$v" ]] || continue
    ins=$(sed -n 's/^INSECURE=//p' "$f" | tail -1); [[ "$ins" == 1 ]] || ins=0
    _xsub_url_ok "$v" "$ins" || { warn "Подписка Xray №$n из бэкапа пропущена"; continue; }
    kv=("URL=$v" "INSECURE=$ins")
    while IFS='=' read -r k v; do
      case "$k" in
        NAME|TITLE) v=$(_xsub_name_ok "$v" 2>/dev/null) || continue ;;
        APP|APPGOT) [[ "$v" =~ ^[a-z0-9-]{1,20}$ ]] || continue ;;
        HWID|HWID_happ|HWID_incy|HWID_v2raytun) _xsub_hwid_ok "$v" || continue ;;
        HWOWN|STAMP|EVERY|UPDATED|CHECKED|COUNT|EXCL|SKIPPED|UP|DOWN|TOTAL|EXPIRE|INTERVAL)
          [[ "$v" =~ ^[0-9]{1,20}$ ]] || continue ;;
        # Длину — отдельно: на повторе {1,20000} glibc съедает гигабайты, и
        # восстановление убивала нехватка памяти
        SKIP) (( ${#v} <= 20000 )) && [[ "$v" =~ ^[A-Za-z0-9_.,-]+$ ]] || continue ;;
        FILTER) v="${v//[[:cntrl:]\\]/ }"; v="${v:0:500}" ;;
        CUSTOM|HEADERS)
          base64 -d <<< "$v" > "$hin" 2>/dev/null && _xsub_hdr_clean "$hin" "$hout" || continue
          v=$(base64 -w0 < "$hout") ;;
        *) continue ;;
      esac
      kv+=("$k=$v")
    done < "$f"
    _xsub_use "$n"
    rm -f "$XRAY_SUB_CONF"
    _xsub_set "${kv[@]}" || { warn "Подписка Xray №$n не записана"; continue; }
    for k in list all; do
      [[ -f "$1/sub$sfx.$k" ]] || continue
      tr -d '\000-\010\013-\037\177\\' < "$1/sub$sfx.$k" | LC_ALL=C grep -aP "^sub$sfx"'_[^\t]{1,64}(\t|$)' \
        | write_file "$XRAY_DIR/sub$sfx.$k" 600
    done
    got=$((got + 1))
  done
  _xsub_use "$was"
  (( got )) || return 0
  xray_sub_watchdog >/dev/null || true
  ok "Подписки Xray: $got"
}

# Правила каскада из бэкапа — с теми же проверками, что при добавлении:
# публичный адрес цели, порты 1-65535, вход не занят AmneziaWG, обфускатором
# или локальным сервисом. Не прошедшее — пропускается с причиной.
_restore_cascade_rules() {  # файл правил из бэкапа
  local p in dst out comment why seen=" " kept=()
  # || [[ -n $p ]]: последняя строка без перевода строки (файл правили руками)
  # иначе молча терялась
  while IFS='|' read -r p in dst out comment || [[ -n "$p" ]]; do
    [[ "$p" == udp || "$p" == tcp ]] || continue
    out="${out//[$'\r']/}" comment="${comment//[$'\r']/}"
    # Поля из чужого файла идут в warn (echo -e) — без управляющих символов и \\
    in="${in//[$'\001'-$'\037'$'\177'\\]/?}" dst="${dst//[$'\001'-$'\037'$'\177'\\]/?}"
    out="${out//[$'\001'-$'\037'$'\177'\\]/?}"
    if why=$(_cascade_rule_invalid "$in" "$dst" "$out"); then
      warn "Каскад из бэкапа: пропущено ${p^^} $in → $dst:$out — $why"; continue
    fi
    [[ "$seen" == *" $p|$in "* ]] && continue
    if why=$(CASCADE_RULES=/dev/null _cascade_port_conflict "$p" "$in"); then
      warn "Каскад из бэкапа: пропущено ${p^^} $in — $why"; continue
    fi
    seen+="$p|$in "
    kept+=("$p|$in|$dst|$out|$comment")
  done < "$1"
  if (( ${#kept[@]} )); then printf '%s\n' "${kept[@]}" | write_file "$CASCADE_RULES" 600
  else rm -f "$CASCADE_RULES"; fi
}

# Хуки конфига из бэкапа (PostUp и т. п.) выполняются от root при подъёме
# интерфейса. Команды не из Тулзы (не iptables, ip_forward, MTU) в меню —
# показать и спросить, в боте и панели — убрать с предупреждением в итоге.
# Проверяется копия, до остановки awg0 и записи на место: непроверенный конфиг
# на месте awg0.conf выполнился бы при перезагрузке.
_restore_hooks() {  # конфиг [разрешённые команды…]
  local conf="$1" bad
  shift
  bad=$(py conf-hooks "$conf" check "$@" 2>&1) || { err "${conf##*/} из бэкапа: ${bad##*$'\n'}"; return 1; }
  [[ -n "$bad" ]] || { py conf-hooks "$conf" fix "$@" >/dev/null; return; }
  warn "В ${conf##*/} из бэкапа — команды, которые выполнятся от root при запуске:"
  sed 's/^/    /; s/\t/ = /' <<< "$bad"
  if (( ! AUTO_MODE )) && ask_yes "  Оставить их? Только если ты сам их туда вписал [y/N]: " n; then
    warn "Команды оставлены"
    return 0
  fi
  py conf-hooks "$conf" fix "$@" >/dev/null || return 1
  warn "Команды убраны из ${conf##*/}"
}

# Подготовить бэкап; зашифрованный без подходящего пароля — спросить его
# (до трёх раз). Пароль — во временный файл (RESTORE_PASS), не в аргументы.
_restore_ask_pass() {  # путь
  local rc=0 try pw f
  _restore_prepare "$1" || rc=$?
  (( rc == 4 )) || return "$rc"
  mktmp f || return 1
  for try in 1 2 3; do
    IFS= read -rs -p "  Пароль бэкапа (Enter — отмена): " pw; echo ""
    [[ -n "$pw" ]] || return 1
    printf '%s\n' "$pw" > "$f"
    RESTORE_PASS="$f"; rc=0
    _restore_prepare "$1" || rc=$?
    (( rc == 4 )) || return "$rc"
  done
  return 4
}

do_backup_key() {
  local c pw pw2
  echo ""
  hdr "Пароль бэкапов"
  echo -e "  ${D}Файлы бэкапов, которые уходят с сервера (в Telegram, скачивание в панели),"
  echo -e "  шифруются паролем (AES-256). Бэкапы на сервере остаются как есть. На этом сервере"
  echo -e "  восстановление без ввода пароля; на другом — спросит его. На компьютере:"
  echo -e "  openssl enc -d -aes-256-cbc -pbkdf2 -iter $BACKUP_ENC_ITER -md sha256 -in ФАЙЛ.enc -out бэкап.tar.gz${N}"
  echo ""
  if backup_key_on; then echo -e "  Пароль : ${G}● задан${N}"; else echo -e "  Пароль : ${D}○ не задан${N}"; fi
  echo ""
  echo -e "  ${C}1)${N} $(backup_key_on && echo "Сменить" || echo "Задать") пароль"
  backup_key_on && echo -e "  ${C}2)${N} Убрать пароль"
  echo -e "  ${W}0)${N} ← Назад"
  read_choice c "${C}  Выбор: ${N}" 0 "$(backup_key_on && echo 2 || echo 1)" 0
  case "$c" in
    1) IFS= read -rs -p "  Новый пароль (8–128 символов): " pw; echo ""
       [[ -n "$pw" ]] || return 0
       # Ввод не виден: опечатка — и зашифрованные бэкапы не открыть
       IFS= read -rs -p "  Ещё раз: " pw2; echo ""
       [[ "$pw" == "$pw2" ]] || { err "Пароли не совпали — пароль не изменён"; return 1; }
       printf '%s\n' "$pw" | backup_key_set ;;
    2) backup_key_clear ;;
  esac
}

do_restore() {
  local list=() i c src name opts=() bad
  mapfile -t list < <(_restore_list)
  (( ${#list[@]} )) || { err "Бэкапов нет в $BACKUP_DIR"; return 1; }
  for i in "${!list[@]}"; do
    name="${list[$i]##*/}"
    if [[ -d "${list[$i]}" ]]; then echo -e "  ${C}$((i + 1)))${N} $name ${D}(полный)${N}"
    else echo -e "  ${C}$((i + 1)))${N} $name"; fi
  done
  read_choice c "${C}  Бэкап (Enter = 1, 0 — отмена): ${N}" 0 "${#list[@]}" 1
  (( c )) || return 0
  src="${list[$((c - 1))]}"
  _restore_ask_pass "$src" || return 1
  bad=$(py meta-check "$RESTORE_SRC/awg0.conf" 2>/dev/null | awk -F'\t' '{printf "%s%s (%s)", (NR > 1 ? ", " : ""), $1, $2}')
  [[ -n "$bad" ]] && warn "В бэкапе у клиентов повреждены метки: $bad — срок или лимит: клиент будет заблокирован до исправления"
  read_confirm "${R}  Текущий сервер будет заменён. Продолжить? (введи yes): ${N}" || return 0
  [[ -d "$RESTORE_SRC/wgobf/etc" ]] && ask_yes "  В бэкапе есть WG + обфускатор — восстановить? [Y/n]: " y && opts+=(wgobf)
  [[ -f "$RESTORE_SRC/tunnels.tar.gz" ]] \
    && ask_yes "  Восстановить настройки туннелей (Xray, exit-ноды, каскад, tun2socks, DNS)? [Y/n]: " y && opts+=(tunnels)
  backup_restore "$src" "${opts[@]}"
}

# backup_restore БЭКАП [wgobf] [tunnels] — сервер и клиенты всегда, остальное по флагам.
backup_restore() {
  local src="$1" label="${1##*/}" new proto rc=0
  shift
  command -v awg-quick &>/dev/null || { err "Нет awg-quick — сначала установи компоненты (Сервер → Установить компоненты)"; return 1; }
  _restore_prepare "$src" || return $?
  src="$RESTORE_SRC"
  # Всё, что пойдёт в awg-quick, проверяется до первого изменения: отвергнутый
  # бэкап оставляет сервер как был
  mktmp new -d || return 1
  cp "$src/awg0.conf" "$new/awg0.conf" || return 1
  if ! _restore_hooks "$new/awg0.conf" \
     || { [[ " $* " == *" wgobf "* && -f "$src/wgobf/$WGOBF_IF.conf" && -d "$src/wgobf/etc" ]] \
          && ! _wgobf_restore_check "$src/wgobf" "$new"; }; then
    err "Бэкап не восстановлен — на сервере ничего не изменено"
    [[ " $* " == *" wgobf "* ]] && info "Если дело в обфускаторе — восстанови без него: сервер и клиенты от него не зависят"
    return 1
  fi
  # Модуль, не умеющий версию бэкапа, такой awg0 не поднимет
  proto=$(SERVER_CONF="$new/awg0.conf"; server_proto)
  if [[ "$proto" == 3* ]]; then
    proto_supported "$proto" || rc=$?
    if (( rc == 1 )); then
      err "В бэкапе сервер AWG $proto, а модуль или tools её не умеют — обнови их (Сервер → Модуль ядра) и повтори"
      err "Бэкап не восстановлен — на сервере ничего не изменено"
      return 1
    fi
  fi
  # Клиентов, которых в бэкапе нет, восстановление убирает вместе с ключами
  auto_backup restore || _without_backup || return 1
  op_locked _backup_restore_run "$src" "$new" "$label" "$@"
}
_backup_restore_run() {  # распакованный бэкап, проверенные конфиги, имя, что ещё восстановить
  local src="$1" new="$2" label="$3" port f bad snap="" up=0
  shift 3
  if server_exists; then
    _params_snapshot snap && conf_keep_copy pre_restore \
      || { err "Копия текущего сервера не записана — ничего не изменено"; return 1; }
  fi
  _traffic_flush
  awg-quick down "$SERVER_CONF" &>/dev/null || ip link del "$AWG_IF" &>/dev/null || true
  if ! _restore_awg_files "$src" "$new/awg0.conf"; then
    [[ -n "$snap" ]] && _params_restore "$snap" "Бэкап не записан — возвращаю прежний сервер"
    return 1
  fi
  # Бэкап с другого VPS: NAT — на аплинк этого сервера
  conf_uplink_sync force || true
  conf_meta_sync || true
  client_files_sync_suffix
  # awg0 — сразу, до туннелей: не поднялся — прежний сервер возвращается, и
  # остальное не тронуто. На чистом сервере возвращать нечего — ставим всё
  ip_forward_enable
  if awg_up_diag; then up=1
  elif [[ -n "$snap" ]]; then
    _params_restore "$snap" "awg0 не поднялся с конфигом из бэкапа — возвращаю прежний сервер"
    err "Бэкап не восстановлен"
    return 1
  fi
  ok "Сервер и клиенты: $(client_files | wc -l) кл."
  [[ -f "$src/traffic.json" ]] && { py traffic-merge "$TRAFFIC_DB" "$src/traffic.json" \
    || warn "Счётчики трафика из бэкапа не приняты — лимиты считаются заново"; }
  # Повреждённые метки клиентов (бэкап правили руками или подменили): срок и
  # лимит — таймер блокирует до исправления, скорость и режим лимита не действуют
  bad=$(py meta-check "$SERVER_CONF" 2>/dev/null | awk -F'\t' '{printf "%s%s (%s)", (NR > 1 ? ", " : ""), $1, $2}')
  [[ -n "$bad" ]] && warn "У клиентов повреждены метки: $bad. Срок или лимит — клиент заблокирован, пока не задать их заново; скорость — не ограничивается"
  _restore_warp "$src"
  for f in "$@"; do
    case "$f" in
      wgobf) [[ -f "$src/wgobf/$WGOBF_IF.conf" && -d "$src/wgobf/etc" ]] && { wgobf_restore "$src/wgobf" "$new" || true; } ;;
      tunnels) _restore_tunnels "$src" ;;
    esac
  done
  # Восстановление на чистый сервер: автозапуск и порт в UFW
  setup_autostart
  port=$(server_port)
  [[ -n "$port" ]] && ufw_allow "$port/udp" AmneziaWG
  expire_install
  web_vpn_changed
  if (( up )); then ok "awg0 поднят"; else err "awg0 не поднялся — конфиг: $SERVER_CONF"; return 1; fi
  [[ -n "$snap" && -n "$AUTO_BACKUP" ]] && info "Прежний сервер и клиенты — в авто-бэкапе $AUTO_BACKUP"
  success_box "Восстановлено из $label"
  log_info "восстановление из $label"
}
