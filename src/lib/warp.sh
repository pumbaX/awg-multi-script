# WARP (Cloudflare): выход клиентов через Cloudflare, когда IP сервера в
# блок-листах. Два бэкенда с одним интерфейсом warp0 — поэтому список
# клиентов, правила и статус в боте от бэкенда не зависят:
#   wg    — kernel WireGuard, профиль от wgcf. Быстрый, нужен модуль wireguard.
#   usque — MASQUE поверх QUIC в userspace. Без модулей ядра, дороже по CPU.

warp_backend() {
  local b
  b=$(tr -d '[:space:]' 2>/dev/null < "$WARP_BACKEND_FILE" || true)
  [[ "$b" == usque ]] && echo usque || echo wg
}

warp_wg_possible()    { [[ -d /sys/module/wireguard ]] || modprobe wireguard 2>/dev/null; }
# Профиль есть (wg или usque) — WARP можно включать
warp_configured()     { [[ -f "$WARP_CONF" || -s "$USQUE_CONF" ]]; }
warp_usque_possible() {
  [[ -n "$(go_arch)" ]] || return 1
  [[ -c /dev/net/tun ]] || modprobe tun 2>/dev/null
  [[ -c /dev/net/tun ]]
}

_warp_deps() {
  need_cmds wg:wireguard-tools ping:iputils-ping || return 1
  mkdir -p /etc/wireguard && chmod 700 /etc/wireguard
}

_warp_state_write() {  # бэкенд
  mkdir -p "$WARP_DIR"
  printf 'active\nbackend=%s\nclient_net=%s\niface=%s\n' "$1" "$(server_net)" "$(uplink_iface)" > "$WARP_STATE"
}

# ── Бэкенд wg ─────────────────────────────────────────────
_wgcf_install() {
  local arch vers=() v tmp
  command -v wgcf &>/dev/null && wgcf --help &>/dev/null && return 0
  arch=$(go_arch)
  [[ -n "$arch" ]] || { err "Архитектура $(uname -m) не поддерживается wgcf"; return 1; }
  v=$(gh_latest_tag ViRb3/wgcf)
  [[ -n "$v" ]] && vers+=("${v#v}")
  vers+=("${WGCF_FALLBACK_VERS[@]}")
  mktmp tmp || return 1
  for v in "${vers[@]}"; do
    info "Скачиваю wgcf v$v..."
    if gh_fetch "https://github.com/ViRb3/wgcf/releases/download/v$v/wgcf_${v}_linux_${arch}" "$tmp" 1000000 elf; then
      # Последняя версия с зеркала без суммы — берём запасную: её сумма известна
      [[ "$GH_CHECK" == none ]] && { warn "wgcf v$v с зеркала сверить не с чем — пробую запасную версию"; continue; }
      install -m 755 "$tmp" /usr/local/bin/wgcf
      wgcf --help &>/dev/null && { ok "wgcf v$v установлен"; return 0; }
    fi
  done
  err "wgcf не скачался ни напрямую, ни через зеркала"
  return 1
}

_wgcf_register() {
  local i delay=3 out
  mkdir -p "$WARP_DIR"
  [[ -f "$WARP_ACCOUNT" ]] && { info "Аккаунт WARP уже зарегистрирован"; return 0; }
  for i in 1 2 3; do
    info "Регистрация в Cloudflare, попытка $i/3..."
    if out=$(cd "$WARP_DIR" && wgcf register --accept-tos 2>&1) && [[ -f "$WARP_ACCOUNT" ]]; then
      chmod 600 "$WARP_ACCOUNT"
      ok "Аккаунт WARP зарегистрирован"
      return 0
    fi
    (( i < 3 )) && { sleep "$delay"; delay=$(( delay * 2 )); }
  done
  err "Регистрация не удалась: $(tail -1 <<< "$out")"
  info "С российских VPS API Cloudflare часто недоступен — зарегистрируй профиль"
  info "в другом месте и импортируй его: пункт «Импорт wgcf-profile.conf»"
  return 1
}

_wgcf_generate() {
  local keep=""
  # Найденный узел и обфускация (поиск, «Подобрать обфускацию») переживают
  # перевыпуск профиля — ключ Warp+, переустановка
  if [[ -f "$WARP_CONF" ]] && grep -q '^Endpoint' "$WARP_CONF" && mktmp keep; then cp "$WARP_CONF" "$keep"; fi
  (cd "$WARP_DIR" && wgcf generate) >/dev/null 2>&1 && [[ -f "$WARP_PROFILE" ]] \
    || { err "wgcf generate не сработал"; return 1; }
  install -m 600 "$WARP_PROFILE" "$WARP_CONF"
  if [[ -n "$keep" ]] && py warp-merge "$WARP_CONF" "$keep" &>/dev/null; then
    py warp-merge "$WARP_PROFILE" "$keep" &>/dev/null || true
  fi
  ok "Профиль: $WARP_CONF"
}

warp_wg_install() { _warp_deps && _wgcf_install && _wgcf_register && _wgcf_generate; }

warp_license() {
  local key
  info "Ключ Warp+ — в приложении 1.1.1.1: Аккаунт → Ключ (формат xxxx-xxxx-xxxx)"
  read_line key "${C}  Ключ (Enter — отмена): ${N}"
  [[ -z "$key" ]] && return 0
  warp_license_set "$key"
}

warp_license_set() {  # ключ
  local key="$1" type
  [[ -f "$WARP_ACCOUNT" ]] && grep -q '^license_key\|^access_token\|^device_id' "$WARP_ACCOUNT" \
    || { err "Сначала зарегистрируй аккаунт WARP"; return 1; }
  [[ "$key" =~ ^[A-Za-z0-9]+-[A-Za-z0-9]+-[A-Za-z0-9]+$ ]] || { err "Неверный формат ключа"; return 1; }
  # printf — встроенный: ключ не попадает в аргументы процессов
  { grep -v '^license_key' "$WARP_ACCOUNT"; printf 'license_key = "%s"\n' "$key"; } | write_file "$WARP_ACCOUNT" 600 \
    || { err "Не записался $WARP_ACCOUNT"; return 1; }
  (cd "$WARP_DIR" && wgcf update) &>/dev/null || { err "Cloudflare не принял ключ"; return 1; }
  type=$(cd "$WARP_DIR" && wgcf status 2>/dev/null | grep -oP 'Account type\s*:\s*\K\S+' || true)
  case "$type" in
    unlimited|limited|premium) ok "Warp+ активирован ($type)"; echo "$type" > "$WARP_DIR/account_type" ;;
    *) warn "Ключ применён, но Warp+ не активен (${type:-тип неизвестен})"; rm -f "$WARP_DIR/account_type" ;;
  esac
  _wgcf_generate || return 1
  warp_is_up && info "Туннель работает на старом профиле — перезапусти его"
  return 0
}

# Профиль со stdin в виде, который разбирает warp_wg_bringup: без \r и
# пробелов по краям строк, «Ключ = значение» (генераторы пишут и «Ключ=значение»),
# заголовки секций со скобками — при копировании с телефона «[» в начале
# текста теряется, и профиль «Interface]» отвергался целиком.
warp_profile_clean() {
  tr -d '\r' | sed -E -e 's/^[[:space:]]+//; s/[[:space:]]+$//' \
    -e 's/^\[?[Ii]nterface\]?$/[Interface]/; s/^\[?[Pp]eer\]?$/[Peer]/' \
    -e 's/^([A-Za-z0-9]+)[[:space:]]*=[[:space:]]*/\1 = /'
}

# Импорт готового wgcf-profile.conf (регистрация с сервера не проходит).
warp_import() {
  local content k
  _warp_deps || return 1
  echo -e "  Зарегистрируй профиль там, где Cloudflare доступен (например, shell.cloud.google.com):"
  echo -e "  ${G}curl -fsSL -o wgcf https://github.com/ViRb3/wgcf/releases/download/v2.2.30/wgcf_2.2.30_linux_amd64 && chmod +x wgcf && ./wgcf register --accept-tos && ./wgcf generate && cat wgcf-profile.conf${N}"
  echo -e "  Вставь вывод целиком, затем Enter и Ctrl+D:"
  content=$(warp_profile_clean)
  for k in '^\[Interface\]' '^PrivateKey' '^Address' '^\[Peer\]' '^PublicKey' '^Endpoint'; do
    grep -q "$k" <<< "$content" || { err "Не похоже на wgcf-profile.conf: нет ${k//[\\^]/}"; return 1; }
  done
  mkdir -p "$WARP_DIR"
  [[ -f "$WARP_PROFILE" ]] && cp -a "$WARP_PROFILE" "$WARP_PROFILE.bak.$(date +%s)"
  printf '%s\n' "$content" | write_file "$WARP_PROFILE" 600
  install -m 600 "$WARP_PROFILE" "$WARP_CONF"
  [[ -f "$WARP_ACCOUNT" ]] || printf '# импортирован готовый профиль\nimported = true\n' | write_file "$WARP_ACCOUNT" 600
  [[ -n "$(warp_awg_params)" ]] && info "В профиле параметры AmneziaWG — WARP поднимется через AmneziaWG"
  ok "Профиль импортирован — включай туннель"
}

# Параметры AmneziaWG из профиля WARP (Jc, Jmin, Jmax, S1-S4, H1-H4, I1-I5),
# строками «Ключ = значение». Их несут готовые профили «WARP для России»:
# с российских серверов чистый WireGuard к Cloudflare режут, а с мусорными
# пакетами AmneziaWG рукопожатие проходит.
warp_awg_params() {
  sed -nE 's/^[[:space:]]*(Jc|Jmin|Jmax|S[1-4]|H[1-4]|I[1-5])[[:space:]]*=[[:space:]]*(.*[^[:space:]])[[:space:]]*$/\1 = \2/p' \
    "$WARP_CONF" 2>/dev/null
}

# wg или awg — чем говорить с warp0: из профиля с параметрами AWG он amneziawg
warp_tool() { if ip -d link show "$WARP_IF" 2>/dev/null | grep -q amneziawg; then echo awg; else echo wg; fi; }

# Поднимает warp0 из профиля и уводит в него клиентов. Работает и в
# скрипте автозапуска, поэтому без вывода в интерфейс пользователя.
warp_wg_bringup() {
  local priv pub ep mtu addr a tmp obf kind=wireguard tool=wg
  [[ -f "$WARP_CONF" && -f "$SERVER_CONF" ]] || return 1
  ip link show "$WARP_IF" &>/dev/null && return 0
  priv=$(awk -F' = ' '/^PrivateKey/{print $2; exit}' "$WARP_CONF")
  pub=$(awk -F' = ' '/^PublicKey/{print $2; exit}' "$WARP_CONF")
  ep=$(awk -F' = ' '/^Endpoint/{print $2; exit}' "$WARP_CONF")
  mtu=$(awk -F' = ' '/^MTU/{print $2; exit}' "$WARP_CONF")
  # Только IPv4-адрес: IPv6 в туннель не пускаем (утечки, IPv6 часто выключен)
  for a in $(awk -F' = ' '/^Address/{print $2}' "$WARP_CONF" | tr ',' ' '); do
    [[ "$a" == *.* ]] && addr="$a"
  done
  [[ -n "$priv" && -n "$pub" && -n "$ep" && -n "${addr:-}" ]] || { echo "профиль WARP не разобран" >&2; return 1; }
  # Профиль с параметрами AmneziaWG — через AmneziaWG: wg их не знает и отверг бы
  obf=$(warp_awg_params)
  if [[ -n "$obf" ]] && command -v awg >/dev/null; then kind=amneziawg; tool=awg; else obf=""; fi
  ip link add dev "$WARP_IF" type "$kind" || return 1
  # Временный файл — в /etc/wireguard: пакетный wg на Ubuntu 26.04 не читает
  # из /tmp (AppArmor), а /etc/wireguard — каталог root:700.
  tmp="/etc/wireguard/.warp0.$$"
  printf '[Interface]\nPrivateKey = %s\n%s\n\n[Peer]\nPublicKey = %s\nAllowedIPs = 0.0.0.0/0\nEndpoint = %s\n' \
    "$priv" "$obf" "$pub" "$ep" > "$tmp"
  chmod 600 "$tmp"
  if ! "$tool" setconf "$WARP_IF" "$tmp"; then rm -f "$tmp"; ip link del "$WARP_IF"; return 1; fi
  rm -f "$tmp"
  ip -4 addr add "$addr" dev "$WARP_IF"
  ip link set mtu "${mtu:-1280}" up dev "$WARP_IF" || { ip link del "$WARP_IF"; return 1; }
  # Health-check возвращает WARP без клиентов: маршруты — только после ответа Cloudflare
  [[ -n "${WARP_NO_RT:-}" ]] && return 0
  rt_up "$WARP_IF" "$WARP_TABLE" "$WARP_PEERS" "${addr%/*}"
}

_warp_autostart_install() {
  emit_script "$WARP_AUTOSTART_SCRIPT" 'warp_wg_bringup' \
    WARP_CONF WARP_IF WARP_TABLE WARP_PEERS "${RT_FUNCS[@]}" warp_awg_params warp_wg_bringup || return 1
  write_unit awg-warp.service <<EOF
[Unit]
Description=AWG Toolza — WARP для клиентов AWG
After=network-online.target awg-quick@awg0.service
Wants=network-online.target
ConditionPathExists=$WARP_STATE
ConditionPathExists=$WARP_CONF

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$WARP_AUTOSTART_SCRIPT

[Install]
WantedBy=multi-user.target
EOF
  systemctl enable awg-warp.service &>/dev/null
}

# ── Бэкенд usque ──────────────────────────────────────────
_usque_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo linux_amd64 ;; aarch64|arm64) echo linux_arm64 ;;
    armv7l|armv7) echo linux_armv7 ;; *) echo "" ;;
  esac
}

_usque_install_bin() {
  local arch ver tmp asset want chk
  "$USQUE_BIN" version &>/dev/null && return 0
  arch=$(_usque_arch)
  need_cmds unzip:unzip || return 1
  ver=$(gh_latest_tag Diniboy1123/usque); ver="${ver#v}"
  ver="${ver:-$USQUE_FALLBACK_VER}"
  mktmp tmp -d || return 1
  asset="usque_${ver}_${arch}.zip"
  info "Скачиваю usque v$ver..."
  gh_fetch "https://github.com/Diniboy1123/usque/releases/download/v$ver/$asset" "$tmp/u.zip" 100000 zip \
    || { err "usque не скачался"; return 1; }
  chk="$GH_CHECK"
  if [[ "$chk" == none && "$ver" != "$USQUE_FALLBACK_VER" ]]; then
    # Последняя версия с зеркала без суммы — берём запасную: её сумма известна
    warn "usque v$ver с зеркала сверить не с чем — беру запасную v$USQUE_FALLBACK_VER"
    ver="$USQUE_FALLBACK_VER"; asset="usque_${ver}_${arch}.zip"
    gh_fetch "https://github.com/Diniboy1123/usque/releases/download/v$ver/$asset" "$tmp/u.zip" 100000 zip \
      || { err "usque не скачался"; return 1; }
    chk="$GH_CHECK"
  fi
  if [[ "$chk" != sum ]] && gh_fetch "https://github.com/Diniboy1123/usque/releases/download/v$ver/checksums.txt" "$tmp/sums" 64 any; then
    want=$(awk -v a="$asset" '$2 == a {print $1; exit}' "$tmp/sums")
    sha256_check "$tmp/u.zip" "$want" || { [[ $? == 1 ]] && { err "Контрольная сумма usque не совпала"; return 1; }; }
  fi
  unzip -oq "$tmp/u.zip" usque -d "$tmp" && install -m 755 "$tmp/usque" "$USQUE_BIN" || return 1
  "$USQUE_BIN" version &>/dev/null || { rm -f "$USQUE_BIN"; err "usque не запускается"; return 1; }
  ok "usque v$ver установлен"
}

_usque_register() {
  local i delay=5 out
  mkdir -p "$USQUE_DIR" && chmod 700 "$USQUE_DIR"
  [[ -s "$USQUE_CONF" ]] && return 0
  for i in 1 2 3 4; do
    info "Регистрация usque, попытка $i/4..."
    out=$("$USQUE_BIN" register --accept-tos --config "$USQUE_CONF" 2>&1) && [[ -s "$USQUE_CONF" ]] \
      && { chmod 600 "$USQUE_CONF"; ok "Устройство зарегистрировано"; return 0; }
    # Лимит частоты регистраций — не ошибка, а «приходи позже»
    grep -qiE '429|rate.?limit|too many' <<< "$out" && warn "Cloudflare ограничил частоту регистраций"
    (( i < 4 )) && { sleep "$delay"; delay=$(( delay * 3 )); }
  done
  err "Регистрация usque не удалась — подожди 10-15 минут и повтори"
  return 1
}

# Хук on-connect: usque вызывает его при каждом (пере)подключении и передаёт
# USQUE_IFACE, USQUE_IPV4, USQUE_ENDPOINT. main-таблицу не трогаем: пример из
# документации usque заворачивает туда default и отрезает сервер от SSH.
usque_on_connect() {
  local dev="${USQUE_IFACE:-$WARP_IF}" src="${USQUE_IPV4:-}" ep gw up
  ep="${USQUE_ENDPOINT:-}"; ep="${ep#[}"; ep="${ep%%]*}"; ep="${ep%%:*}"
  read -r gw up < <(ip -4 route show default | awk '{for(i=1;i<NF;i++){if($i=="via")g=$(i+1); if($i=="dev")d=$(i+1)} print g, d; exit}')
  [[ "$ep" =~ ^[0-9.]+$ && -n "$gw" ]] && ip route replace "$ep/32" via "$gw" dev "$up" 2>/dev/null
  rt_up "$dev" "$WARP_TABLE" "$WARP_PEERS" "${src%%/*}"
  echo "$(date '+%F %T') on-connect: $dev ${src:-?} ${USQUE_ENDPOINT:-?}" >> "$USQUE_LOG"
}

_usque_write() {
  emit_script "$USQUE_UP_HOOK" 'usque_on_connect' WARP_IF WARP_TABLE WARP_PEERS USQUE_LOG \
    "${RT_FUNCS[@]}" usque_on_connect || return 1
  # При обрыве правила не снимаем: usque сам переподключается, а снос правил
  # на каждый разрыв по простою дал бы мигание маршрутов.
  printf '#!/bin/sh\necho "$(date "+%%F %%T") on-disconnect: ${USQUE_EVENT:-?}" >> %s\n' "$USQUE_LOG" \
    | write_file "$USQUE_DOWN_HOOK" 755
  printf 'net.core.rmem_max = 7500000\nnet.core.wmem_max = 7500000\n' | write_file "$USQUE_SYSCTL" 644
  sysctl -q -p "$USQUE_SYSCTL" &>/dev/null || true
  # --no-tunnel-ipv6: IPv6 в туннель не пускаем, а на хостах с выключенным
  # IPv6 usque без него не может создать TUN вообще.
  write_unit awg-usque.service <<EOF
[Unit]
Description=AWG Toolza — WARP через usque (MASQUE)
After=network-online.target awg-quick@awg0.service
Wants=network-online.target
ConditionPathExists=$USQUE_CONF

[Service]
ExecStart=$USQUE_BIN nativetun --config $USQUE_CONF --interface-name $WARP_IF --no-tunnel-ipv6 --always-reconnect --on-connect $USQUE_UP_HOOK --on-disconnect $USQUE_DOWN_HOOK
Restart=always
RestartSec=5
StandardOutput=append:$USQUE_LOG
StandardError=append:$USQUE_LOG

[Install]
WantedBy=multi-user.target
EOF
}

warp_usque_install() { _usque_install_bin && _usque_register && _usque_write; }

# ── Включение / выключение ────────────────────────────────
warp_up() {
  local be i had=""
  server_exists || { err "Сначала создай сервер"; return 1; }
  [[ -f "$WARP_STATE" ]] && had=1
  tunnel_guard warp || return 1
  warp_is_up && { info "WARP уже включён"; return 0; }
  be=$(warp_backend)
  peers_sync "$WARP_PEERS"; peers_seed "$WARP_PEERS"
  if [[ "$be" == usque ]]; then
    [[ -s "$USQUE_CONF" && -x "$USQUE_BIN" ]] || { err "usque не установлен — «Установить и зарегистрировать»"; return 1; }
    _usque_write || return 1
    systemctl enable awg-usque.service &>/dev/null
    systemctl restart awg-usque.service || { err "awg-usque не стартовал: journalctl -u awg-usque"; return 1; }
    for i in {1..20}; do warp_is_up && break; sleep 1; done
  else
    _warp_deps || return 1
    [[ -f "$WARP_CONF" ]] || { err "Нет профиля WARP — «Установить и зарегистрировать» или импорт"; return 1; }
    warp_wg_bringup || { err "warp0 не поднялся"; return 1; }
  fi
  info "Проверяю выход через Cloudflare..."
  for i in 1 2 3; do
    [[ -n "$(iface_egress_ip "$WARP_IF" 5)" ]] && break
    (( i == 3 )) && {
      if [[ -n "$had" && "$(rt_fail_mode warp)" == block ]]; then err "Через WARP трафик не идёт — клиенты ждут его без интернета (режим «блокировать»)"
      else err "Через WARP трафик не идёт — выключаю, клиенты остаются напрямую"; fi
      [[ "$be" == wg ]] && info "Попробуй найти рабочий endpoint (warpscout) или импортировать профиль"
      [[ "$be" == wg && -z "$(warp_awg_params)" ]] && info "С российских серверов чистый WireGuard к Cloudflare часто режут — помогает профиль с параметрами AmneziaWG (Jc, Jmin, Jmax)"
      # WARP упал раньше, а health-check включён — он и дальше пробует вернуть его сам
      if [[ -n "$had" ]] && unit_active awg-warp-healthcheck.timer; then
        warp_failover
        info "Health-check продолжит пробовать сам и вернёт WARP, когда Cloudflare ответит"
      # «Блокировать»: перезапуск не удался — это сбой, а не выключение: клиентов не отпускаем
      elif [[ -n "$had" && "$(rt_fail_mode warp)" == block ]]; then
        warp_failover
        info "Выключи WARP — клиенты пойдут напрямую; включи health-check — он вернёт WARP сам"
      else
        warp_down quiet
      fi
      return 1
    }
    sleep 2
  done
  _warp_state_write "$be"
  rm -f "$WARP_STATE.failed"
  [[ "$be" == wg ]] && _warp_autostart_install
  tunnel_fallen_off warp
  _tunfail_units || true
  ok "WARP включён: клиентов через туннель — $(grep -c . "$WARP_PEERS" || true)"
  info "SSH и трафик самого сервера идут напрямую"
}

# Остановить WARP, не выключая: warp0 нет, а состояние и автозапуск остаются —
# «блокировать» держит клиентов, пока warp_up поднимает его снова. usque — при
# любом бэкенде: после смены бэкенда прежняя служба возвращала бы свой warp0.
_warp_halt() {
  rt_down "$WARP_IF" "$WARP_TABLE"
  systemctl stop awg-usque.service awg-warp.service &>/dev/null || true
  ip link del "$WARP_IF" &>/dev/null || true
}
_warp_autostart_off() { systemctl disable awg-usque.service awg-warp.service &>/dev/null || true; }

# Перезапуск: был включён — остаётся включённым и при неудаче (как упавший)
warp_restart() {
  if [[ -f "$WARP_STATE" ]]; then _warp_halt; else warp_down quiet; fi
  warp_up
}

warp_down() {
  # Состояние — раньше маршрутов: в режиме «блокировать» rt_down иначе удержал бы клиентов
  rm -f "$WARP_STATE"
  _warp_halt
  _warp_autostart_off
  rm -f "$WARP_STATE" "$WARP_STATE.failed"
  [[ "${1:-}" == quiet ]] || ok "WARP выключен — клиенты идут напрямую"
}

# ── Health-check ──────────────────────────────────────────
# Раз в минуту — пинг 1.1.1.1 через warp0. Три провала подряд — клиенты WARP
# уходят напрямую (warp_failover), а WARP остаётся включённым. Дальше
# health-check сам возвращает его, пока не вернёт или пока WARP либо
# health-check не выключат: первые 10 попыток — раз в минуту, потом раз в
# 5 минут (сеть хостера может лежать часами). Пробует без клиентов: warp0
# поднимается без их маршрутов, и только ответ Cloudflare возвращает их в туннель.
warp_ping() { ping -c3 -i0.5 -W2 -I "$WARP_IF" 1.1.1.1 &>/dev/null; }

# Клиенты WARP — напрямую, WARP остаётся включённым с меткой .failed.
warp_failover() {
  rt_down "$WARP_IF" "$WARP_TABLE"
  # usque держит warp0 сам: гасим службу, иначе warp_is_up остаётся истинным,
  # warp_up отвечает «уже включён», а хук usque при реконнекте вернёт правила.
  [[ "$(cat "$WARP_BACKEND_FILE" 2>/dev/null)" == usque ]] && systemctl stop awg-usque.service 2>/dev/null
  ip link del "$WARP_IF" 2>/dev/null
  if [[ -f "$WARP_STATE" ]]; then echo failed > "$WARP_STATE.failed"; fi
}

# Автопилот: WARP молчит — другой узел той же страны (awg2 api warp endpoint auto:
# скан и перенос в профиль), не чаще раза в WARP_AUTOPILOT_GAP секунд. Клиенты
# к этому времени уже напрямую. 0 — узел найден и записан в профиль.
_warp_autopilot() {
  local now last
  [[ -f "$WARP_AUTOPILOT" && -x "$WARPSCOUT_BIN" && -x "$SCRIPT_PATH" ]] || return 1
  [[ "$(cat "$WARP_BACKEND_FILE" 2>/dev/null)" != usque ]] || return 1
  now=$(date +%s); last=$(cat "$WARP_AUTOPILOT_LAST" 2>/dev/null || echo 0)
  [[ "$last" =~ ^[0-9]+$ ]] || last=0
  (( now - last >= WARP_AUTOPILOT_GAP )) || return 1
  echo "$now" > "$WARP_AUTOPILOT_LAST"
  echo "$(date '+%F %T') AUTOPILOT: WARP не отвечает — ищу другой узел" >> "$WARP_HEALTH_LOG"
  if timeout 900 "$SCRIPT_PATH" api warp endpoint auto >/dev/null 2>&1; then
    echo "$(date '+%F %T') AUTOPILOT: новый узел $(awk -F' = ' '/^Endpoint/{print $2; exit}' "$WARP_CONF")" >> "$WARP_HEALTH_LOG"
    return 0
  fi
  echo "$(date '+%F %T') AUTOPILOT: рабочий узел не найден — WARP вернётся сам, когда ответит" >> "$WARP_HEALTH_LOG"
  return 1
}

warp_health_recover() {
  local r="$WARP_HEALTH_RETRY" n i src
  # Автопилот искал узел минуты — за это время WARP могли выключить
  [[ -f "$WARP_STATE" ]] || return 0
  n=$(( $(cat "$r" 2>/dev/null || echo 0) + 1 ))
  echo "$n" > "$r"
  (( n <= 10 || n % 5 == 0 )) || return 0
  # Пока WARP лежал, включили другой туннель — ему не мешаем
  [[ -z "$(tunnel_conflict warp)" ]] || return 0
  if (( n == 1 || n % 60 == 0 )); then echo "$(date '+%F %T') RETRY $n: пробую вернуть WARP" >> "$WARP_HEALTH_LOG"; fi
  if [[ "$(cat "$WARP_BACKEND_FILE" 2>/dev/null)" == usque ]]; then
    # usque поднимает warp0 и маршруты клиентов сам, когда достучится до Cloudflare
    systemctl start awg-usque.service 2>/dev/null || return 0
    for i in {1..15}; do ip link show "$WARP_IF" &>/dev/null && break; sleep 1; done
    [[ -f "$WARP_STATE" ]] || { systemctl stop awg-usque.service 2>/dev/null; ip link del "$WARP_IF" 2>/dev/null; return 0; }
    if ! { ip link show "$WARP_IF" &>/dev/null && warp_ping; }; then warp_failover; return 0; fi
  else
    WARP_NO_RT=1 warp_wg_bringup 2>/dev/null || return 0
    if ! warp_ping; then
      ip link del "$WARP_IF" 2>/dev/null
      # Узел так и молчит — автопилот ищет другой: следующая попытка пойдёт через него
      _warp_autopilot || true
      return 0
    fi
    # Пока пинговали, WARP выключили или включили другой туннель — клиентов не уводим
    if [[ ! -f "$WARP_STATE" || -n "$(tunnel_conflict warp)" ]]; then ip link del "$WARP_IF" 2>/dev/null; return 0; fi
    src=$(ip -4 -o addr show dev "$WARP_IF" 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4; exit}')
    rt_up "$WARP_IF" "$WARP_TABLE" "$WARP_PEERS" "$src" || { warp_failover; return 0; }
  fi
  rm -f "$WARP_STATE.failed" "$r"
  echo 0 > "$WARP_HEALTH_FAILS"
  echo "$(date '+%F %T') RECOVERED: WARP снова работает, клиенты WARP — в туннеле (попытка $n)" >> "$WARP_HEALTH_LOG"
}

warp_health_run() {
  local f="$WARP_HEALTH_FAILS" n src
  command -v ping >/dev/null || exit 0
  if ! ip link show "$WARP_IF" &>/dev/null; then
    # WARP включён, а туннеля нет: health-check увёл клиентов или warp0 не поднялся при загрузке
    [[ -f "$WARP_STATE" ]] && warp_health_recover
    exit 0
  fi
  if warp_ping; then
    echo 0 > "$f"
    # Попытку вернуть WARP прервали между подъёмом warp0 и маршрутами — доставить маршруты
    if [[ -f "$WARP_STATE" ]] && ! ip route show table "$WARP_TABLE" 2>/dev/null | grep -q '^default'; then
      src=$(ip -4 -o addr show dev "$WARP_IF" 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4; exit}')
      rt_up "$WARP_IF" "$WARP_TABLE" "$WARP_PEERS" "$src"
    fi
    exit 0
  fi
  n=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 ))
  echo "$n" > "$f"
  echo "$(date '+%F %T') FAIL $n/3" >> "$WARP_HEALTH_LOG"
  (( n >= 3 )) || exit 0
  warp_failover
  rm -f "$WARP_HEALTH_RETRY"
  if [[ "$(rt_fail_mode warp)" == block ]]; then
    echo "$(date '+%F %T') FAILOVER: клиенты WARP удержаны (режим «блокировать»), WARP вернётся сам" >> "$WARP_HEALTH_LOG"
  else
    echo "$(date '+%F %T') FAILOVER: клиенты идут напрямую, WARP вернётся сам" >> "$WARP_HEALTH_LOG"
  fi
  # Автопилот: клиенты уже не ждут — другой узел и сразу попытка вернуть WARP
  if _warp_autopilot; then warp_health_recover; fi
  return 0
}

_warp_health_emit() {
  emit_script "$WARP_HEALTH_SCRIPT" 'warp_health_run' WARP_IF WARP_TABLE WARP_STATE WARP_CONF WARP_PEERS \
    WARP_BACKEND_FILE WARP_HEALTH_LOG WARP_HEALTH_FAILS WARP_HEALTH_RETRY XRAY_IF XRAY_UNIT T2S_UNIT EXITS_UNIT "${RT_FUNCS[@]}" \
    SCRIPT_PATH WARPSCOUT_BIN WARP_AUTOPILOT WARP_AUTOPILOT_LAST WARP_AUTOPILOT_GAP \
    unit_active warp_is_up xray_is_up t2s_is_up exits_is_up tunnel_conflict \
    warp_awg_params warp_wg_bringup warp_ping warp_failover _warp_autopilot warp_health_recover warp_health_run
}

warp_health_on() {
  _warp_health_emit || return 1
  write_unit awg-warp-healthcheck.service <<EOF
[Unit]
Description=AWG Toolza — проверка WARP

[Service]
Type=oneshot
ExecStart=$WARP_HEALTH_SCRIPT
EOF
  write_unit awg-warp-healthcheck.timer <<'EOF'
[Unit]
Description=AWG Toolza — проверка WARP раз в минуту

[Timer]
OnBootSec=2min
OnUnitActiveSec=60s

[Install]
WantedBy=timers.target
EOF
  systemctl enable --now awg-warp-healthcheck.timer &>/dev/null \
    && ok "Health-check включён: раз в минуту; WARP не отвечает — клиенты напрямую, WARP вернётся сам"
}

warp_health_off() {
  remove_unit awg-warp-healthcheck.timer awg-warp-healthcheck.service
  # Автопилот живёт в health-check: без него он не работает
  rm -f "$WARP_HEALTH_SCRIPT" "$WARP_HEALTH_FAILS" "$WARP_HEALTH_RETRY" "$WARP_AUTOPILOT" "$WARP_AUTOPILOT_LAST"
}

# ── warpscout: поиск рабочего endpoint ────────────────────
# Запомнена в $STATE_DIR/warpscout_ver до смены бинаря: статус WARP спрашивает
# её на каждом открытии, а запуск сканера на слабом VPS заметен
_warpscout_version() {
  local key k v cache="$STATE_DIR/warpscout_ver"
  key=$(stat -c '%Y:%s:%i' "$WARPSCOUT_BIN" 2>/dev/null) || return 0
  if read -r k v 2>/dev/null < "$cache" && [[ "$k" == "$key" && -n "$v" ]]; then echo "$v"; return 0; fi
  v=$("$WARPSCOUT_BIN" version 2>/dev/null | grep -oE '[0-9]+(\.[0-9]+)+' | head -1)
  [[ -n "$v" ]] && mkdir -p "$STATE_DIR" && echo "$key $v" > "$cache" 2>/dev/null
  echo "$v"
}

# Последняя версия warpscout с GitHub — официальным установщиком (он же обновляет)
_warpscout_install() {
  local f out
  [[ "$(go_arch)" =~ ^(amd64|arm64)$ ]] || { err "warpscout — только amd64/arm64"; return 1; }
  rm -f "$STATE_DIR/warpscout_ver"           # запомненная версия — от прежнего бинаря
  mktmp f || return 1
  curl -4 -fsSL --max-time 60 https://raw.githubusercontent.com/vernette/warpscout/master/install.sh -o "$f" \
    || { err "Не скачался установщик warpscout (GitHub недоступен?)"; return 1; }
  if ! out=$(INSTALL_DIR="${WARPSCOUT_BIN%/*}" sh "$f" -y 2>&1) || ! "$WARPSCOUT_BIN" version &>/dev/null; then
    err "warpscout не установился:"
    _warpscout_tail <<< "$out"
    return 1
  fi
}

# Вывод warpscout без цветов, рамок и пустых строк — последние строки, для причины сбоя
_warpscout_tail() {
  sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | tr -d '\r' | grep -vE '^[[:space:]]*$|[╭╮╰╯│─]' | tail -n 8 | sed 's/^/      /'
}

_warpscout_ready() {
  if ! "$WARPSCOUT_BIN" version &>/dev/null; then
    info "Ставлю warpscout..."
    _warpscout_install || return 1
  fi
  mkdir -p "$WARPSCOUT_DIR" && chmod 700 "$WARPSCOUT_DIR"
  local out
  [[ -s "$WARPSCOUT_ACCOUNT" ]] || out=$(cd "$WARPSCOUT_DIR" && HOME="${HOME:-/root}" \
    "$WARPSCOUT_BIN" register -a "$WARPSCOUT_ACCOUNT" 2>&1 </dev/null) \
    || { err "Регистрация warpscout не удалась:"; _warpscout_tail <<< "${out:-}"; return 1; }
}

# Обновить warpscout (кнопка «Обновить скаут»): аккаунт остаётся прежним
warpscout_update() {
  local was now
  rm -f "$STATE_DIR/warpscout_ver"
  was=$(_warpscout_version)
  info "${was:+Сейчас warpscout $was — }ставлю последнюю версию с GitHub..."
  _warpscout_install || return 1
  now=$(_warpscout_version)
  if [[ -n "$was" && "$was" == "$now" ]]; then ok "warpscout $now — уже последняя версия"
  else ok "warpscout ${was:+$was → }$now"; fi
}

# Запуск warpscout: в stdout — его вывод без цветов. Каталог — свой: туда же он
# пишет отчёт скана (иначе — в текущий, хоть в /), отчёты не копятся.
# WS_TIMEOUT — предел в секундах: по нему SIGINT, и find-junk отдаёт лучшее найденное.
_warpscout_run() {
  (
    cd "$WARPSCOUT_DIR" || exit 1
    if [[ -n "${WS_TIMEOUT:-}" ]]; then HOME="${HOME:-/root}" timeout -s INT "$WS_TIMEOUT" "$WARPSCOUT_BIN" "$@"
    else HOME="${HOME:-/root}" "$WARPSCOUT_BIN" "$@"; fi
  ) 2>&1 </dev/null | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g' | tr -d '\r'
  rm -f "$WARPSCOUT_DIR"/warpscout-report-*.txt 2>/dev/null
  return 0
}

# Ключей -P, -conf, -gen-i1 и find-junk нет у старых сборок: не узнала ключ —
# поставить последнюю и повторить. Обновление — раз в 10 минут, не на каждый скан.
_warpscout_go() {
  local out mark="$WARPSCOUT_DIR/.updated"
  out=$(_warpscout_run "$@")
  if grep -qE 'flag provided but not defined|unknown (command|subcommand)' <<< "$out" \
     && [[ -z "$(find "$mark" -mmin -10 2>/dev/null)" ]]; then
    touch "$mark"
    info "Этой сборке warpscout не хватает нужных ключей — ставлю последнюю..." >&2
    _warpscout_install >&2 && out=$(_warpscout_run "$@")
  fi
  printf '%s\n' "$out"
}

_warpscout_scan() { _warpscout_go scan -p awg -a "$WARPSCOUT_ACCOUNT" "$@"; }

# Обфускация профиля WARP → ключи скана: узлы проверяются с тем, с чем поднимется
# warp0. Нет её в профиле — сканер берёт свою (и она уйдёт в профиль с узлом).
WS_ARGS=()
_warpscout_param_args() {
  local line k v
  WS_ARGS=()
  while IFS= read -r line; do
    k="${line%% = *}"; v="${line#* = }"
    case "$k" in
      Jc) WS_ARGS+=(-jc "$v") ;; Jmin) WS_ARGS+=(-jmin "$v") ;; Jmax) WS_ARGS+=(-jmax "$v") ;; I1) WS_ARGS+=(-i1 "$v") ;;
    esac
  done < <(warp_awg_params)
}

# Обфускация профиля одной строкой: «Jc 6 · Jmin 10 · Jmax 50 · I1»; нет — пусто
warp_obfs_line() {
  local line k v out=()
  while IFS= read -r line; do
    k="${line%% = *}"; v="${line#* = }"
    if [[ "$k" == I[1-5] ]]; then out+=("$k"); else out+=("$k $v"); fi
  done < <(warp_awg_params)
  (( ${#out[@]} )) || return 0
  printf '%s' "${out[0]}"
  (( ${#out[@]} > 1 )) && printf ' · %s' "${out[@]:1}"
  echo
}

# Дата-центр Cloudflare по коду из cdn-cgi/trace: FRA → «Frankfurt, Германия (FRA)»;
# неизвестный код — как есть (таблица — в помощнике, py colo)
colo_label() {
  local city="" cc="" name=""
  [[ "${1:-}" =~ ^[A-Z]{3}$ ]] || { printf '%s' "${1:-}"; return 0; }
  IFS=$'\t' read -r city cc name < <(pyc "colo-$1" "" colo "$1" 2>/dev/null) || true
  if [[ -n "$city" ]]; then printf '%s, %s (%s)' "$city" "${name:-$cc}" "$1"; else printf '%s' "$1"; fi
}

# Страна по коду: DE → «Германия (DE)»; нет в таблице — код. Таблица не
# меняется — ответ запоминается в памяти (статус WARP спрашивает его дважды)
# и на диске (pyc): каждое открытие статуса — это был отдельный Python
declare -gA _CC_LABEL=()
cc_label() {
  local cc="" name=""
  [[ "${1:-}" =~ ^[A-Z]{2}$ ]] || { printf '%s' "${1:-}"; return 0; }
  if [[ -z "${_CC_LABEL[$1]:-}" ]]; then
    IFS=$'\t' read -r cc name < <(pyc "cc-$1" "" colo-find "$1" 2>/dev/null) || true
    if [[ "$cc" == "$1" && -n "$name" ]]; then _CC_LABEL[$1]="$name ($1)"; else _CC_LABEL[$1]=$1; fi
  fi
  printf '%s' "${_CC_LABEL[$1]}"
}

# Страна поиска: две буквы — запомнить (её держит и автопилот), пусто — любая,
# auto — запомненная. Итог — в WS_CC.
WS_CC=""
_warp_country() {
  local cc="${1:-}"
  if [[ "$cc" == auto ]]; then
    cc=$(cat "$WARP_SCOUT_COUNTRY" 2>/dev/null || true)
    [[ "$cc" =~ ^[A-Z]{2}$ ]] || cc=""
  else
    [[ -z "$cc" || "$cc" =~ ^[A-Za-z]{2}$ ]] || { err "Страна — две буквы (DE, NL)"; return 1; }
    cc="${cc^^}"
    mkdir -p "$WARP_DIR"
    if [[ -n "$cc" ]]; then echo "$cc" > "$WARP_SCOUT_COUNTRY"; else rm -f "$WARP_SCOUT_COUNTRY"; fi
  fi
  WS_CC="$cc"
}

# Найденное сканером → в профиль: ключи и адрес свои, узел и обфускация — сканера
# (py warp-merge). warp0 поднят: обфускация та же — новый адрес на ходу, другая —
# warp0 заново (тип интерфейса wireguard ↔ amneziawg меняется только так).
# 0 — применено, 2 — не вышло (повтор скана не поможет).
warp_apply_found() {  # конфиг warpscout
  local was now ep
  was=$(warp_awg_params)
  py warp-merge "$WARP_CONF" "$1" || { err "Конфиг сканера не разобран"; return 2; }
  [[ -f "$WARP_PROFILE" ]] && py warp-merge "$WARP_PROFILE" "$1" &>/dev/null
  now=$(warp_awg_params)
  ep=$(awk -F' = ' '/^Endpoint/{print $2; exit}' "$WARP_CONF")
  if warp_is_up; then
    if [[ "$was" == "$now" ]]; then
      _warp_endpoint_live "$ep"
    else
      ip link del "$WARP_IF" 2>/dev/null
      warp_wg_bringup || { err "warp0 не поднялся с новой обфускацией — профиль: $WARP_CONF"; return 2; }
    fi
  fi
  ok "Endpoint: $ep"
  [[ "$was" == "$now" ]] || ok "Обфускация AmneziaWG: $(warp_obfs_line)"
  return 0
}

# Скан с конфигом лучшего узла (-conf; -P — без узлов, которые DPI рвёт посреди
# сессии): найденное — сразу в профиль. 0 — применено, 1 — рабочих узлов нет
# (вывод сканера — в WS_OUT), 2 — найдено, но не применилось.
WS_OUT=""
_warp_scan_apply() {
  rm -f "$WARPSCOUT_FOUND"
  WS_OUT=$(_warpscout_scan -P "$@" -conf "$WARPSCOUT_FOUND")
  [[ -s "$WARPSCOUT_FOUND" ]] || return 1
  warp_apply_found "$WARPSCOUT_FOUND"
  local rc=$?
  rm -f "$WARPSCOUT_FOUND"
  return "$rc"
}

# Куда с этого сервера вообще доходит WARP: тот же скан без страны (-json) →
# WS_REACH — коды стран узлов с рабочими endpoint. Узел решает сеть Cloudflare
# по пути от сервера: из одной сети достижимы лишь несколько дата-центров, и
# нужной страны среди них может не быть — тогда скан со страной пуст при любой
# обфускации. 0 — разобрано (WS_REACH может быть пуст: узлов нет вовсе),
# 1 — вывод не разобран (сборка без -json): о стране ничего не известно.
WS_REACH=()
_warp_reach() {
  local out rc=0
  WS_REACH=()
  out=$(_warpscout_scan -P "$@" -json 2>/dev/null)
  mapfile -t WS_REACH < <(py ws-countries <<< "$out" 2>/dev/null; echo "rc=$?")
  [[ "${WS_REACH[-1]}" == rc=0 ]] || rc=1
  unset 'WS_REACH[-1]'
  return "$rc"
}

# Страны WS_REACH человеческими словами: «Нидерланды (NL), Германия (DE)»
_warp_reach_line() {
  local cc out=()
  for cc in "${WS_REACH[@]}"; do out+=("$(cc_label "$cc")"); done
  local IFS=,; printf '%s' "${out[*]}" | sed 's/,/, /g'
}

# Узлы есть, но не в стране WS_CC (по обычной выборке) — 0
_warp_cc_missing() {
  [[ -n "$WS_CC" ]] && (( ${#WS_REACH[@]} )) || return 1
  [[ " ${WS_REACH[*]} " != *" $WS_CC "* ]]
}

# Широкий поиск в стране WS_CC: из каждой подсети не 5 адресов, а
# WARP_WIDE_SAMPLE — один /24 раздаёт разные дата-центры, и в большой выборке
# находятся те, которых нет в обычной. Код — как у _warp_scan_apply.
_warp_wide_country() {
  info "В обычной выборке узлов в стране $(cc_label "$WS_CC") нет — широкий поиск: по $WARP_WIDE_SAMPLE адресов из каждой подсети вместо 5, не дольше минуты..."
  # Туннели — по 40 разом (обычно 10): втрое больше адресов за то же время
  WS_TIMEOUT="$WARP_WIDE_TIME" _warp_scan_apply "$@" -n "$WARP_WIDE_SAMPLE" -jt 40 -country "$WS_CC"
}

# Ни обычный, ни широкий поиск в стране ничего не дали: дело не в обфускации
_warp_cc_fail() {
  err "В стране $(cc_label "$WS_CC") узлов WARP с этого сервера не нашлось — дело не в обфускации"
  (( ${#WS_REACH[@]} )) && info "Отсюда WARP доходит до: $(_warp_reach_line)"
  info "Дата-центр выбирает сеть Cloudflare по пути от сервера — выбери «Любая страна» или страну из списка"
}

# Лучший узел по замерам warpscout → в профиль, вместе с обфускацией AmneziaWG, с
# которой он прошёл. $1 — страна (DE, NL…), пусто — любая, auto — как в прошлый
# раз (автопилот). Пусто — ещё раз (сбой сети на миг), потом — его же слова о причине.
warp_endpoint_best() {
  local try rc
  [[ "$(warp_backend)" == wg ]] || { err "Только для бэкенда wg"; return 1; }
  _warp_country "${1:-}" || return 1
  _warpscout_ready || return 1
  _warpscout_param_args
  for try in 1 2; do
    if (( try == 1 )); then info "Сканирую (минута-две)..."; else info "Пусто — сканирую ещё раз..."; fi
    _warp_scan_apply "${WS_ARGS[@]}" ${WS_CC:+-country "$WS_CC"}
    rc=$?
    (( rc == 1 )) || return "$(( rc ? 1 : 0 ))"
    # Страна задана и пусто — вдруг её отсюда просто не достать: повтор не поможет
    if (( try == 1 )) && [[ -n "$WS_CC" ]]; then
      local landed=0
      grep -qiE 'no endpoint landed on country' <<< "$WS_OUT" && landed=1
      info "Проверяю, до каких стран отсюда доходит WARP..."
      _warp_reach "${WS_ARGS[@]}"
      # Узлы есть, но не в этой стране (или сканер сам так сказал) — повтор той
      # же выборки не поможет, поможет только большая
      if _warp_cc_missing || (( landed )); then
        _warp_wide_country "${WS_ARGS[@]}"
        rc=$?
        (( rc == 0 )) && return 0
        (( rc == 1 )) && _warp_cc_fail
        return 1
      fi
    fi
  done
  err "warpscout не нашёл рабочий endpoint${WS_CC:+ в стране $(cc_label "$WS_CC")} — его вывод:"
  _warpscout_tail <<< "$WS_OUT"
  info "WARP при этом может работать и на текущем endpoint. Не помогает — «Подобрать обфускацию»"
  return 1
}

# «Подобрать обфускацию»: сначала готовые первые пакеты I1 — они решают чаще
# всего, потом перебор мусорных пакетов find-junk (до WARP_JUNK_TIME секунд; по
# SIGINT он отдаёт лучший набор). Найденное — в профиль, как при поиске узла.
WARP_I1_KINDS=(quic dns stun sip random)
warp_obfs_find() {  # [страна|auto]
  local g rc f args=()
  [[ "$(warp_backend)" == wg ]] || { err "Только для бэкенда wg"; return 1; }
  _warp_country "${1:-auto}" || return 1
  _warpscout_ready || return 1
  for g in "${WARP_I1_KINDS[@]}"; do
    info "Первый пакет «$g»: сканирую${WS_CC:+ в стране $(cc_label "$WS_CC")} (минута-две)..."
    # Со страной — сперва скан без неё: узлы с этим пакетом есть, но не в той
    # стране — широкий поиск в ней, другие пакеты тут не помогут; узлов нет
    # вовсе — следующий пакет.
    # Вывод не разобран (старая сборка) — сразу скан со страной, как раньше
    if [[ -n "$WS_CC" ]] && _warp_reach -gen-i1 "$g"; then
      if _warp_cc_missing; then
        _warp_wide_country -gen-i1 "$g"
        rc=$?
        (( rc == 0 )) && { ok "Подошёл первый пакет «$g»"; return 0; }
        (( rc == 1 )) && _warp_cc_fail
        return 1
      fi
      (( ${#WS_REACH[@]} )) || { warn "«$g» — рабочих узлов нет"; continue; }
    fi
    _warp_scan_apply -gen-i1 "$g" ${WS_CC:+-country "$WS_CC"}
    rc=$?
    (( rc == 0 )) && { ok "Подошёл первый пакет «$g»"; return 0; }
    (( rc == 2 )) && return 1
    warn "«$g» — рабочих узлов нет"
  done
  info "Готовые первые пакеты не прошли — подбираю мусорные пакеты перебором (до $(( WARP_JUNK_TIME / 60 )) минут)..."
  mktmp f || return 1
  WS_TIMEOUT="$WARP_JUNK_TIME" _warpscout_go find-junk -gen-i1 random -plain -a "$WARPSCOUT_ACCOUNT" > "$f"
  mapfile -t args < <(py ws-junk "$f" 2>/dev/null)
  if (( ! ${#args[@]} )); then
    err "Перебор не нашёл рабочий набор — вывод warpscout:"
    _warpscout_tail < "$f"
    info "Сеть режет WARP по WireGuard целиком — остаётся бэкенд usque (MASQUE): «Сменить бэкенд»"
    return 1
  fi
  info "Набор найден — выбираю узел с ним..."
  _warp_scan_apply "${args[@]}" ${WS_CC:+-country "$WS_CC"}
  rc=$?
  (( rc == 0 )) && { ok "Обфускация подобрана перебором"; return 0; }
  (( rc == 1 )) && { err "С найденным набором узел не прошёл повторную проверку — вывод warpscout:"; _warpscout_tail <<< "$WS_OUT"; }
  return 1
}

_warp_endpoint_live() {  # ip:порт → поднятому warp0
  local pub
  pub=$("$(warp_tool)" show "$WARP_IF" peers 2>/dev/null | head -1)
  [[ -n "$pub" ]] && "$(warp_tool)" set "$WARP_IF" peer "$pub" endpoint "$1"
}

warp_endpoint_set() {  # ip:порт
  [[ "$1" =~ ^[0-9.]+:[0-9]+$ ]] || { err "Endpoint — IP:порт, а не «$1»"; return 1; }
  sed -i "s|^Endpoint = .*|Endpoint = $1|" "$WARP_CONF" "$WARP_PROFILE" 2>/dev/null
  if warp_is_up; then _warp_endpoint_live "$1"; fi
  ok "Endpoint: $1"
}

# Страна выхода WARP в меню: название, город или код (Германия, Frankfurt, DE),
# Enter — любая. Несколько совпадений — выбор номером. Итог — код в WARP_ASKED_CC
WARP_ASKED_CC=""
warp_ask_country() {
  local q rows=() i c
  while true; do
    WARP_ASKED_CC=""
    read_line q "${C}  Страна выхода — название, город или код (Enter — любая): ${N}"
    [[ -n "${q// /}" ]] || return 0
    mapfile -t rows < <(py colo-find "$q" 2>/dev/null)
    case ${#rows[@]} in
      0) warn "Не нашлось: «$q» — напиши иначе (Германия, Frankfurt, DE)"; continue ;;
      1) WARP_ASKED_CC="${rows[0]%%$'\t'*}"; info "Страна: ${rows[0]#*$'\t'} (${WARP_ASKED_CC})"; return 0 ;;
    esac
    (( ${#rows[@]} <= 30 )) || { warn "Нашлось ${#rows[@]} — уточни запрос"; continue; }
    for i in "${!rows[@]}"; do printf "  %2d) %s ${D}%s${N}\n" "$((i + 1))" "${rows[$i]#*$'\t'}" "${rows[$i]%%$'\t'*}"; done
    read_choice c "${C}  Номер (0 — искать иначе): ${N}" 0 "${#rows[@]}" 0
    (( c )) || continue
    WARP_ASKED_CC="${rows[$((c - 1))]%%$'\t'*}"
    return 0
  done
}

warp_find_endpoint() {
  local c rep lines=() i out ip
  [[ "$(warp_backend)" == wg ]] || { warn "Только для бэкенда wg"; return 0; }
  echo -e "  ${C}1)${N} Найти лучший и применить"
  echo -e "  ${C}2)${N} Показать список и выбрать"
  read_choice c "${C}  Выбор [1-2] (Enter = 1): ${N}" 1 2 1
  if [[ "$c" == 1 ]]; then
    warp_ask_country
    warp_endpoint_best "$WARP_ASKED_CC"
    return
  fi
  _warpscout_ready || return 1
  _warpscout_param_args
  info "Сканирую (минута-две)..."
  mktmp rep || return 1
  out=$(_warpscout_scan -P "${WS_ARGS[@]}" -plain -o "$rep")
  mapfile -t lines < <(grep -oE '[0-9]{1,3}(\.[0-9]{1,3}){3}:[0-9]+' "$rep" 2>/dev/null | sort -u)
  (( ${#lines[@]} )) || { err "Рабочих endpoint не найдено — вывод warpscout:"; _warpscout_tail <<< "$out"; return 1; }
  for i in "${!lines[@]}"; do printf "  %2d) %s\n" "$((i + 1))" "${lines[$i]}"; done
  read_choice c "${C}  Выбор (0 — отмена): ${N}" 0 "${#lines[@]}" 0
  (( c == 0 )) && return 0
  ip="${lines[$((c - 1))]}"
  # Обфускация узла — та, с которой его проверили: конфиг для этого адреса
  info "Проверяю ${ip%:*} ещё раз..."
  _warp_scan_apply "${WS_ARGS[@]}" -target "${ip%:*}" && return 0
  err "Повторная проверка ${ip%:*} не прошла — выбери другой или «Найти лучший»"
  return 1
}

# Автопилот: health-check увидел, что WARP молчит, — клиенты уже напрямую, а он
# ищет другой узел той же страны и пробует вернуть WARP сразу. Работает вместе с
# health-check: выключили его — выключен и автопилот.
warp_autopilot() {  # on|off
  case "${1:-}" in
    on)
      [[ "$(warp_backend)" == wg ]] || { err "Автопилот — только для бэкенда wg"; return 1; }
      warp_configured || { err "WARP не настроен"; return 1; }
      mkdir -p "$WARP_DIR"; : > "$WARP_AUTOPILOT"
      unit_active awg-warp-healthcheck.timer || warp_health_on >/dev/null || return 1
      _warp_health_emit || return 1
      ok "Автопилот включён: WARP перестал отвечать — клиенты напрямую, а он ищет другой узел$(
        [[ -s "$WARP_SCOUT_COUNTRY" ]] && echo " в стране $(cc_label "$(cat "$WARP_SCOUT_COUNTRY")")") и возвращает WARP" ;;
    off) rm -f "$WARP_AUTOPILOT"; ok "Автопилот выключен" ;;
    *) err "Автопилот: on | off"; return 1 ;;
  esac
}

# ── Бэкенд, статус, удаление ──────────────────────────────
warp_switch_backend() {
  local target=wg
  [[ "$(warp_backend)" == wg ]] && target=usque
  ask_yes "  Переключить бэкенд $(warp_backend) → $target? Туннель прервётся на несколько секунд [y/N]: " n || return 0
  warp_set_backend "$target"
}

warp_set_backend() {  # wg|usque — с установкой, если нужно
  local cur target="$1" was_up=0
  cur=$(warp_backend)
  [[ "$target" == wg || "$target" == usque ]] || { err "Бэкенд: wg | usque"; return 1; }
  [[ "$target" == "$cur" ]] && { ok "Бэкенд уже $cur"; return 0; }
  if [[ "$target" == wg ]] && ! warp_wg_possible; then err "Нет модуля ядра wireguard"; return 1; fi
  if [[ "$target" == usque ]] && ! warp_usque_possible; then err "usque здесь не работает (нет /dev/net/tun или архитектура)"; return 1; fi
  # Включённый (и упавший) — остановить вместе со службой прежнего бэкенда:
  # иначе usque поднимал бы свой warp0 рядом с новым
  if [[ -f "$WARP_STATE" ]]; then was_up=1; _warp_halt; _warp_autostart_off
  elif warp_is_up; then was_up=1; warp_down quiet; fi
  echo "$target" | write_file "$WARP_BACKEND_FILE" 644
  if ! "warp_${target}_install"; then
    err "Установка $target не удалась — возвращаю $cur"
    echo "$cur" | write_file "$WARP_BACKEND_FILE" 644
    (( was_up )) && warp_up
    return 1
  fi
  (( was_up )) && warp_up
  ok "Бэкенд WARP: $(warp_backend)"
}

# cdn-cgi/trace через warp0. В читающем вызове API ответ помнится 2 минуты (без
# ответа — 30 с) для того же бэкенда и узла: экран «Туннели» ждал его каждый раз
# до 4 с. Меню и health-check спрашивают Cloudflare сами, без памяти
warp_trace() {
  local ep="" l key ts="" k="" body now ttl f="$STATE_DIR/warp-trace"
  [[ -f "$WARP_CONF" ]] && while IFS= read -r l; do
    [[ "$l" =~ ^[[:space:]]*Endpoint[[:space:]]*=[[:space:]]*(.*)$ ]] && { ep="${BASH_REMATCH[1]}"; break; }
  done < "$WARP_CONF"
  key="$(warp_backend)|$ep"
  now=${EPOCHSECONDS:-$(date +%s)}
  if [[ -n "${API_RO:-}" && -f "$f" ]]; then
    { read -r ts; read -r k; body=$(cat); } < "$f" 2>/dev/null
    if [[ "$ts" =~ ^[0-9]+$ && "$k" == "$key" ]]; then
      if [[ "$body" == *"warp="* ]]; then ttl=120; else ttl=30; fi
      (( now - ts < ttl )) && { printf '%s\n' "$body"; return 0; }
    fi
  fi
  body=$(curl -4 -s --max-time 4 --interface "$WARP_IF" https://cloudflare.com/cdn-cgi/trace 2>/dev/null || true)
  { printf '%s\n%s\n%s\n' "$now" "$key" "$body" > "$f"; } 2>/dev/null || true
  printf '%s\n' "$body"
}

warp_status() {
  local be trace st colo wip n total o cc
  be=$(warp_backend)
  echo -e "  Бэкенд    : ${W}$be${N}"
  if warp_is_up; then
    trace=$(warp_trace)
    st=$(sed -n 's/^warp=//p' <<< "$trace"); colo=$(sed -n 's/^colo=//p' <<< "$trace"); wip=$(sed -n 's/^ip=//p' <<< "$trace")
    case "$st" in
      plus) echo -e "  Туннель   : ${G}● Warp+${N}" ;;
      on)   echo -e "  Туннель   : ${G}● WARP${N}" ;;
      "")   echo -e "  Туннель   : ${R}▲ Cloudflare не отвечает${N}" ;;
      *)    echo -e "  Туннель   : ${Y}▲ интерфейс есть, трафик мимо WARP ($st)${N}" ;;
    esac
    # Дата-центр Cloudflare, через который сейчас выходит WARP (город и страна)
    [[ ( "$st" == on || "$st" == plus ) && -n "$colo" ]] && echo -e "  Дата-центр: ${W}$(colo_label "$colo")${N}"
    [[ -n "$wip" ]] && echo -e "  Внешний IP: ${C}$wip${N}"
    n=$(grep -c . "$WARP_PEERS" 2>/dev/null || true); total=$(clients_name_ip | wc -l)
    echo -e "  Клиентов  : ${W}${n:-0}${N} из $total через WARP"
  elif [[ -f "$WARP_STATE.failed" ]]; then
    echo -e "  Туннель   : ${R}выключен health-check'ом (WARP не отвечал)${N}"
  else
    echo -e "  Туннель   : ${D}○ выключен${N}"
  fi
  if unit_active awg-warp-healthcheck.timer; then echo -e "  Health    : ${G}● вкл${N}"
  else echo -e "  Health    : ${D}○ выкл${N}"; fi
  if [[ "$be" == wg && -f "$WARP_CONF" ]]; then
    o=$(warp_obfs_line)
    if [[ -n "$o" ]]; then echo -e "  Обфускация: ${W}AmneziaWG${N} ${D}$o${N}"
    else echo -e "  Обфускация: ${D}нет — чистый WireGuard${N}"; fi
    if [[ -f "$WARP_AUTOPILOT" ]]; then
      cc=$(cat "$WARP_SCOUT_COUNTRY" 2>/dev/null || true)
      if [[ -n "$cc" ]]; then echo -e "  Автопилот : ${G}● вкл${N} ${D}страна $(cc_label "$cc")${N}"
      else echo -e "  Автопилот : ${G}● вкл${N} ${D}любая страна${N}"; fi
    else echo -e "  Автопилот : ${D}○ выкл${N}"; fi
  fi
}

warp_remove() {
  read_confirm "${R}  Удалить WARP (аккаунт, профиль, службы)? (введи yes): ${N}" || return 0
  warp_uninstall
}

warp_uninstall() {
  warp_down quiet
  warp_health_off
  remove_unit awg-warp.service awg-usque.service
  rm -rf "$WARP_DIR" "$WARP_CONF" /usr/local/bin/wgcf "$WARP_AUTOSTART_SCRIPT" \
         "$USQUE_BIN" "$USQUE_UP_HOOK" "$USQUE_DOWN_HOOK" "$USQUE_SYSCTL" "$WARP_BACKEND_FILE"
  # Регистрация usque упирается в лимит Cloudflare — её конфиг не удаляем молча
  [[ -s "$USQUE_CONF" ]] && info "Регистрация usque оставлена: $USQUE_CONF"
  ok "WARP удалён"
}

do_warp_menu() {
  local c be
  while true; do
    be=$(warp_backend)
    echo ""
    hdr "WARP (Cloudflare)"
    warp_status
    echo ""
    echo -e "  ${C}1)${N} Установить и зарегистрировать ($be)"
    echo -e "  ${C}2)${N} Включить туннель"
    echo -e "  ${C}3)${N} Выключить туннель"
    echo -e "  ${C}4)${N} Клиенты в WARP"
    echo -e "  ${C}5)${N} Health-check вкл/выкл"
    if [[ "$be" == wg ]]; then
      echo -e "  ${C}6)${N} Warp+ (ключ)"
      echo -e "  ${C}7)${N} Импорт wgcf-profile.conf"
      echo -e "  ${C}8)${N} Поиск рабочего endpoint (warpscout)"
      echo -e "  ${C}9)${N} Обновить warpscout ${D}— сканер endpoint${N}"
      echo -e "  ${C}o)${N} Подобрать обфускацию ${D}— WARP режут: первый пакет, затем перебор${N}"
      echo -e "  ${C}a)${N} Автопилот вкл/выкл ${D}— WARP молчит: другой узел сам${N}"
    fi
    echo -e "  ${C}b)${N} Сменить бэкенд (wg ↔ usque)"
    echo -e "  ${R}d)${N} Удалить WARP"
    echo -e "  ${W}0)${N} ← Назад"
    read_choice c "${C}  Выбор: ${N}" 0 9 0 "b|d|o|a"
    case "$c" in
      1) if [[ "$be" == wg ]]; then warp_wg_install || true; else warp_usque_install || true; fi ;;
      2) warp_up || true ;;
      3) warp_down ;;
      4) tunnel_peers_menu "Клиенты в WARP" "$WARP_PEERS" "$WARP_IF" "$WARP_TABLE"; continue ;;
      5) if unit_active awg-warp-healthcheck.timer; then warp_health_off; ok "Health-check выключен"; else warp_health_on; fi ;;
      6) [[ "$be" == wg ]] && { warp_license || true; } ;;
      7) [[ "$be" == wg ]] && { warp_import || true; } ;;
      8) [[ "$be" == wg ]] && { warp_find_endpoint || true; } ;;
      9) [[ "$be" == wg ]] && { warpscout_update || true; } ;;
      o) [[ "$be" == wg ]] && { warp_obfs_find auto || true; } ;;
      a) [[ "$be" == wg ]] && { if [[ -f "$WARP_AUTOPILOT" ]]; then warp_autopilot off; else warp_autopilot on || true; fi; } ;;
      b) warp_switch_backend || true ;;
      d) warp_remove || true ;;
      0) return 0 ;;
    esac
    pause
  done
}
