#!/usr/bin/env bash
# Установка zapret2-web на роутер из готового bundle.
# Запуск: sudo bash install-router.sh [опции]
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ORIGINAL_ARGS=("$@")

INSTALL_DIR=""
ENV_FILE=""
IMAGE_TAR=""
ASSUME_YES=0
FORCE=0
DRY_RUN=0
GENERATED_PASSWORD=0

declare -A CFG=()

ENV_KEYS=(
    APP_VERSION TARGET_PLATFORM IMAGE_NAME IMAGE_ARCHIVE IMAGE_SHA256
    CONTAINER_NAME COMPOSE_PROJECT_NAME INSTALL_DIR
    WEB_BIND WEB_PORT WEB_USER WEB_PASSWORD WEB_PASSWORD_FILE WEB_AUTH_DISABLED
    ZAPRET_SERVICE CONTROL_MODE CONTROL_TIMEOUT
    ZAPRET_CONFIG_PATH ZAPRET_BIN ZAPRET_DATA_ROOT
    ZAPRET_INSTALL_DIR ZAPRET_BACKUP_ROOT ZAPRET_UPDATE_TIMEOUT
)

usage() {
    cat <<'EOF'
Установка zapret2-web на роутер.

Использование:
  sudo bash install-router.sh [опции]

Опции:
  --env FILE       файл install.env (по умолчанию рядом со скриптом)
  --image FILE     tar-архив образа (по умолчанию из install.env или *.tar)
  --dir DIR        каталог установки (по умолчанию из install.env)
  --yes, -y        не спрашивать подтверждение
  --force          продолжать при предупреждениях (занятый порт, чужой IP)
  --dry-run        только проверить параметры и показать compose
  -h, --help       эта справка

Если install.env нет и запуск интерактивный, скрипт спросит параметры.
EOF
}

log()  { printf '==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --env)
            [[ $# -ge 2 ]] || die "--env требует значение"
            ENV_FILE="$2"; shift 2 ;;
        --image)
            [[ $# -ge 2 ]] || die "--image требует значение"
            IMAGE_TAR="$2"; shift 2 ;;
        --dir)
            [[ $# -ge 2 ]] || die "--dir требует значение"
            INSTALL_DIR="$2"; shift 2 ;;
        --yes|-y)
            ASSUME_YES=1; shift ;;
        --force)
            FORCE=1; shift ;;
        --dry-run)
            DRY_RUN=1; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            die "Неизвестная опция: $1 (см. --help)" ;;
    esac
done

if [[ $DRY_RUN -eq 0 && ${EUID} -ne 0 ]]; then
    if command -v sudo >/dev/null 2>&1; then
        exec sudo -- bash "$0" "${ORIGINAL_ARGS[@]}"
    fi
    die "Нужен root: запустите через sudo."
fi

host_platform() {
    case "$(uname -m)" in
        x86_64|amd64)   printf 'linux/amd64' ;;
        aarch64|arm64)  printf 'linux/arm64' ;;
        armv7l|armv6l)  printf 'linux/arm/v7' ;;
        *)              printf '' ;;
    esac
}

detect_bind_ip() {
    local ip=""
    if command -v ip >/dev/null 2>&1; then
        ip="$(ip -4 -o addr show scope global 2>/dev/null \
            | awk '$4 ~ /^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)/ {
                sub(/\/.*/, "", $4); print $4; exit
            }')"
    fi
    printf '%s' "${ip:-192.168.10.1}"
}

gen_password() {
    local out="" chunk=""
    while (( ${#out} < 12 )); do
        chunk="$(dd if=/dev/urandom bs=64 count=1 2>/dev/null \
            | LC_ALL=C tr -dc 'A-Za-z0-9' || true)"
        out+="$chunk"
    done
    printf '%s' "${out:0:12}"
}

host_path() {
    local path="$1"
    if [[ "$path" == /host ]]; then
        printf '/'
    elif [[ "$path" == /host/* ]]; then
        printf '/%s' "${path#/host/}"
    else
        printf '%s' "$path"
    fi
}

set_default() {
    local key="$1" value="$2"
    if [[ -z "${CFG[$key]:-}" ]]; then
        CFG["$key"]="$value"
    fi
}

load_env() {
    local file="$1" line key value first last
    [[ -f "$file" ]] || return 1
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        line="${line#$'\xEF\xBB\xBF'}"
        [[ -z "${line//[[:space:]]/}" ]] && continue
        [[ "$line" =~ ^[[:space:]]*# ]] && continue
        [[ "$line" == *=* ]] || die "Некорректная строка в $file: $line"
        key="${line%%=*}"
        value="${line#*=}"
        key="${key//[[:space:]]/}"
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] \
            || die "Некорректный ключ в $file: $key"
        if [[ ${#value} -ge 2 ]]; then
            first="${value:0:1}"
            last="${value: -1}"
            if [[ "$first" == "$last" && ( "$first" == "'" || "$first" == '"' ) ]]; then
                value="${value:1:${#value}-2}"
            fi
        fi
        CFG["$key"]="$value"
    done < "$file"
}

ask() {
    local key="$1" label="$2" default="${3:-}" value
    if [[ -n "$default" ]]; then
        read -rp "$label [$default]: " value
    else
        read -rp "$label: " value
    fi
    [[ -n "$value" ]] || value="$default"
    CFG["$key"]="$value"
}

ask_secret() {
    local value="" confirm=""
    read -rsp "Пароль WEB_PASSWORD (Enter — сгенерировать): " value
    printf '\n'
    if [[ -z "$value" ]]; then
        value="$(gen_password)"
        GENERATED_PASSWORD=1
        printf 'Сгенерирован пароль: %s\n' "$value"
    else
        read -rsp "Повторите пароль: " confirm
        printf '\n'
        [[ "$value" == "$confirm" ]] || die "Пароли не совпадают"
    fi
    CFG[WEB_PASSWORD]="$value"
}

prompt_config() {
    local default_bind default_archive=""
    local -a tars=("$SCRIPT_DIR"/*.tar)

    default_bind="$(detect_bind_ip)"
    if [[ ${#tars[@]} -eq 1 && -f "${tars[0]}" ]]; then
        default_archive="$(basename "${tars[0]}")"
    fi

    printf 'Введите параметры установки (Enter — значение по умолчанию).\n'
    ask WEB_BIND "LAN IPv4 для UI" "$default_bind"
    ask WEB_PORT "Порт UI" "8090"
    ask WEB_USER "Логин UI" "admin"
    ask_secret
    ask INSTALL_DIR "Каталог установки" "/opt/zapret2-web"
    ask IMAGE_NAME "Имя образа" "zapret2-web:latest"
    ask CONTAINER_NAME "Имя контейнера" "zapret2-web"
    ask IMAGE_ARCHIVE "Файл образа (.tar)" "$default_archive"
    ask ZAPRET_SERVICE "systemd-сервис zapret2" "zapret2"
    ask CONTROL_MODE "CONTROL_MODE" "nsenter"
    ask CONTROL_TIMEOUT "CONTROL_TIMEOUT" "20"
    ask ZAPRET_CONFIG_PATH "Конфиг (путь в контейнере)" "/host/opt/zapret2/config"
    ask ZAPRET_BIN "nfqws2 (путь на хосте)" "/opt/zapret2/nfq2/nfqws2"
    ask ZAPRET_DATA_ROOT "Каталог данных" "/var/lib/zapret2"
    ask ZAPRET_INSTALL_DIR "Каталог установки zapret2" "/opt/zapret2"
    ask ZAPRET_BACKUP_ROOT "Каталог бэкапов (путь в контейнере)" "/host/var/backups/zapret2"
    ask ZAPRET_UPDATE_TIMEOUT "Таймаут обновления, секунды" "180"
    CFG[COMPOSE_PROJECT_NAME]="${CFG[CONTAINER_NAME]}"
    CFG[TARGET_PLATFORM]="$(host_platform)"
    CFG[APP_VERSION]="unknown"
}

validate_ipv4() {
    local ip="$1" part
    local -a parts
    [[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
    IFS='.' read -r -a parts <<< "$ip"
    for part in "${parts[@]}"; do
        (( 10#$part >= 0 && 10#$part <= 255 )) || return 1
    done
    return 0
}

validate_path() {
    local key="$1" under_host="${2:-0}"
    local value="${CFG[$key]:-}"
    [[ "$value" =~ ^/[A-Za-z0-9._/+@-]+$ ]] \
        || die "$key: нужен абсолютный Linux-путь без пробелов"
    [[ "$value" != *"/../"* && "$value" != *"/.." && "$value" != "../"* ]] \
        || die "$key: путь не должен содержать .."
    if [[ "$under_host" == "1" && "$value" != /host && "$value" != /host/* ]]; then
        die "$key: должен быть внутри /host, например /host/opt/zapret2/config"
    fi
}

validate_int() {
    local key="$1" min="$2" max="$3"
    local value="${CFG[$key]:-}"
    [[ "$value" =~ ^[0-9]+$ ]] || die "$key: нужно целое число"
    (( 10#$value >= min && 10#$value <= max )) \
        || die "$key: допустимый диапазон $min..$max"
}

validate_name() {
    local key="$1" max="${2:-64}"
    local value="${CFG[$key]:-}"
    [[ "$value" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] \
        || die "$key: только A-Z a-z 0-9 . _ -"
    (( ${#value} <= max )) || die "$key: слишком длинное имя"
}

validate_config() {
    local key value zapret_dir host_config actual

    for key in "${!CFG[@]}"; do
        value="${CFG[$key]}"
        [[ "$value" != *"'"* && "$value" != *$'\n'* && "$value" != *$'\r'* ]] \
            || die "$key: недопустимый символ (кавычка или перевод строки)"
    done

    [[ -n "${CFG[WEB_PASSWORD]:-}" ]] || die "WEB_PASSWORD не задан"
    (( ${#CFG[WEB_PASSWORD]} >= 5 && ${#CFG[WEB_PASSWORD]} <= 12 )) \
        || die "WEB_PASSWORD: от 5 до 12 символов"
    [[ "${CFG[WEB_USER]:-}" =~ ^[A-Za-z0-9._-]{1,64}$ ]] \
        || die "WEB_USER: только A-Z a-z 0-9 . _ -"

    validate_ipv4 "${CFG[WEB_BIND]:-}" || die "WEB_BIND: нужен IPv4-адрес"
    validate_int WEB_PORT 1 65535
    validate_int CONTROL_TIMEOUT 1 3600
    validate_int ZAPRET_UPDATE_TIMEOUT 10 3600

    [[ "${CFG[CONTROL_MODE]:-}" =~ ^(auto|nsenter|systemctl|mock)$ ]] \
        || die "CONTROL_MODE: auto, nsenter, systemctl или mock"
    [[ "${CFG[ZAPRET_SERVICE]:-}" =~ ^[A-Za-z0-9@_.:-]+$ ]] \
        || die "ZAPRET_SERVICE: недопустимое имя сервиса"
    [[ "${CFG[IMAGE_NAME]:-}" =~ ^[A-Za-z0-9][A-Za-z0-9._/:@-]*$ ]] \
        || die "IMAGE_NAME: недопустимое имя образа"
    validate_name CONTAINER_NAME 63
    validate_name COMPOSE_PROJECT_NAME 63

    validate_path INSTALL_DIR
    validate_path ZAPRET_INSTALL_DIR
    validate_path ZAPRET_BIN
    validate_path ZAPRET_DATA_ROOT
    validate_path ZAPRET_CONFIG_PATH 1
    validate_path ZAPRET_BACKUP_ROOT 1

    [[ "${CFG[ZAPRET_DATA_ROOT]}" != /host && "${CFG[ZAPRET_DATA_ROOT]}" != /host/* ]] \
        || die "ZAPRET_DATA_ROOT: укажите путь внутри контейнера, обычно /var/lib/zapret2"

    [ "${CFG[INSTALL_DIR]}" != "/" ] || die "INSTALL_DIR не может быть /"
    zapret_dir="${CFG[ZAPRET_INSTALL_DIR]}"
    if [[ "${CFG[INSTALL_DIR]}" == "$zapret_dir" || "${CFG[INSTALL_DIR]}" == "$zapret_dir"/* ]]; then
        die "INSTALL_DIR не должен совпадать с каталогом zapret2 или быть внутри него"
    fi

    if [[ -n "${CFG[TARGET_PLATFORM]:-}" && -n "$(host_platform)" \
          && "${CFG[TARGET_PLATFORM]}" != "$(host_platform)" ]]; then
        die "Образ собран для ${CFG[TARGET_PLATFORM]}, а роутер — $(host_platform) ($(uname -m))"
    fi

    if [[ "${CFG[WEB_BIND]}" == "0.0.0.0" ]]; then
        warn "WEB_BIND=0.0.0.0 — UI будет доступен со всех интерфейсов. Лучше указать LAN-IP."
    fi

    host_config="$(host_path "${CFG[ZAPRET_CONFIG_PATH]}")"
    [[ -f "$host_config" ]] || warn "Конфиг не найден: $host_config"
    local host_bin
    host_bin="$(host_path "${CFG[ZAPRET_BIN]}")"
    [[ -x "$host_bin" ]] || warn "nfqws2 не найден или не исполняемый: $host_bin"
    [[ -d "${CFG[ZAPRET_INSTALL_DIR]}" ]] \
        || warn "Каталог zapret2 не найден: ${CFG[ZAPRET_INSTALL_DIR]}"
    if command -v systemctl >/dev/null 2>&1; then
        if systemctl is-active --quiet "${CFG[ZAPRET_SERVICE]}" 2>/dev/null; then
            log "Сервис ${CFG[ZAPRET_SERVICE]}: active"
        else
            warn "Сервис ${CFG[ZAPRET_SERVICE]} не active или не найден — UI всё равно установится."
        fi
    fi

    if [[ -n "${CFG[IMAGE_SHA256]:-}" ]]; then
        command -v sha256sum >/dev/null 2>&1 \
            || die "Для проверки IMAGE_SHA256 нужен sha256sum"
        actual="$(sha256sum "$IMAGE_TAR" | awk '{print $1}')"
        expected="${CFG[IMAGE_SHA256],,}"
        [[ "${actual,,}" == "$expected" ]] \
            || die "SHA256 образа не совпал: ожидался ${CFG[IMAGE_SHA256]}, получен $actual"
        log "SHA256 образа: ok"
    fi
}

prepare_host_dirs() {
    local backup
    if [[ ! -d "${CFG[ZAPRET_DATA_ROOT]}" ]]; then
        log "Создаю каталог данных ${CFG[ZAPRET_DATA_ROOT]}"
        install -d -m 755 "${CFG[ZAPRET_DATA_ROOT]}"
    fi
    backup="$(host_path "${CFG[ZAPRET_BACKUP_ROOT]}")"
    if [[ ! -d "$backup" ]]; then
        log "Создаю каталог бэкапов $backup"
        install -d -m 700 "$backup"
    fi
}

resolve_image() {
    if [[ -n "$IMAGE_TAR" ]]; then
        [[ "$IMAGE_TAR" = /* ]] || IMAGE_TAR="$PWD/$IMAGE_TAR"
    elif [[ -n "${CFG[IMAGE_ARCHIVE]:-}" ]]; then
        local archive="${CFG[IMAGE_ARCHIVE]}"
        [[ "$archive" == "$(basename "$archive")" ]] \
            || die "IMAGE_ARCHIVE: укажите только имя файла"
        IMAGE_TAR="$SCRIPT_DIR/$archive"
    else
        local -a tars=("$SCRIPT_DIR"/*.tar)
        if [[ ${#tars[@]} -eq 1 && -f "${tars[0]}" ]]; then
            IMAGE_TAR="${tars[0]}"
        else
            die "Не найден tar-архив образа. Укажите --image или IMAGE_ARCHIVE в install.env"
        fi
    fi
    [[ -f "$IMAGE_TAR" ]] || die "Файл образа не найден: $IMAGE_TAR"
}

render_compose() {
    cat <<'YAML'
services:
  zapret2-web:
    image: ${IMAGE_NAME}
    container_name: ${CONTAINER_NAME}
    restart: unless-stopped
    privileged: true
    pid: host
    ports:
      - "${WEB_BIND}:${WEB_PORT}:8080"
    environment:
      ZAPRET_SERVICE: "${ZAPRET_SERVICE}"
      CONTROL_MODE: "${CONTROL_MODE}"
      CONTROL_TIMEOUT: "${CONTROL_TIMEOUT}"
      WEB_USER: "${WEB_USER}"
      WEB_PASSWORD: "${WEB_PASSWORD}"
      WEB_PASSWORD_FILE: "${WEB_PASSWORD_FILE}"
      WEB_AUTH_DISABLED: "${WEB_AUTH_DISABLED}"
      ZAPRET_CONFIG_PATH: "${ZAPRET_CONFIG_PATH}"
      ZAPRET_BIN: "${ZAPRET_BIN}"
      ZAPRET_DATA_ROOT: "${ZAPRET_DATA_ROOT}"
      ZAPRET_INSTALL_DIR: "${ZAPRET_INSTALL_DIR}"
      ZAPRET_UPDATE_TIMEOUT: "${ZAPRET_UPDATE_TIMEOUT}"
      ZAPRET_BACKUP_ROOT: "${ZAPRET_BACKUP_ROOT}"
    volumes:
      - /:/host:rslave
      - ${ZAPRET_DATA_ROOT}:${ZAPRET_DATA_ROOT}
      - /etc/localtime:/etc/localtime:ro
      - "${INSTALL_DIR}/secrets:/run/secrets:ro"
    stop_grace_period: 30s
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
YAML
}

render_env() {
    local key
    for key in "${ENV_KEYS[@]}"; do
        printf "%s='%s'\n" "$key" "${CFG[$key]:-}"
    done
}

print_summary() {
    printf '\n'
    printf 'Установка:      %s\n' "${CFG[INSTALL_DIR]}"
    printf 'Образ:          %s (%s)\n' "${CFG[IMAGE_NAME]}" "$IMAGE_TAR"
    printf 'SHA256:         %s\n' "${CFG[IMAGE_SHA256]:-—}"
    printf 'Платформа:      %s\n' "${CFG[TARGET_PLATFORM]:-неизвестна}"
    printf 'UI:             http://%s:%s\n' "${CFG[WEB_BIND]}" "${CFG[WEB_PORT]}"
    printf 'Логин:          %s\n' "${CFG[WEB_USER]}"
    printf 'Пароль:         ********\n'
    printf 'Сервис zapret2: %s\n' "${CFG[ZAPRET_SERVICE]}"
    printf 'Данные:         %s\n' "${CFG[ZAPRET_DATA_ROOT]}"
    printf 'Бэкапы:         %s\n' "$(host_path "${CFG[ZAPRET_BACKUP_ROOT]}")"
    printf '\n'
}

check_docker() {
    if ! command -v docker >/dev/null 2>&1; then
        if [[ $DRY_RUN -eq 1 ]]; then
            warn "Docker не найден (dry-run продолжает)"
            return 0
        fi
        die "Docker не установлен. Установите docker-ce и compose plugin."
    fi
    if ! docker info >/dev/null 2>&1; then
        if [[ $DRY_RUN -eq 1 ]]; then
            warn "Docker daemon недоступен (dry-run продолжает)"
            return 0
        fi
        die "Docker daemon недоступен. Запустите Docker и проверьте доступ."
    fi
    if docker compose version >/dev/null 2>&1; then
        COMPOSE=(docker compose)
    elif command -v docker-compose >/dev/null 2>&1; then
        COMPOSE=(docker-compose)
    else
        if [[ $DRY_RUN -eq 1 ]]; then
            warn "docker compose не найден (dry-run продолжает)"
            return 0
        fi
        die "Нужен docker compose plugin или docker-compose."
    fi
}

check_bind_ip() {
    [[ "${CFG[WEB_BIND]}" == "0.0.0.0" ]] && return 0
    command -v ip >/dev/null 2>&1 || return 0
    if ! ip -4 -o addr show 2>/dev/null \
        | awk '{print $4}' | cut -d/ -f1 | grep -qx "${CFG[WEB_BIND]}"; then
        if [[ $FORCE -eq 1 || $DRY_RUN -eq 1 ]]; then
            warn "IP ${CFG[WEB_BIND]} не найден на интерфейсах"
        else
            die "IP ${CFG[WEB_BIND]} не найден на интерфейсах. Укажите LAN-IP или --force"
        fi
    fi
}

check_port() {
    command -v ss >/dev/null 2>&1 || return 0
    if ss -ltnH 2>/dev/null \
        | awk -v bind="${CFG[WEB_BIND]}" -v port="${CFG[WEB_PORT]}" '
            {
                addr = $4
                n = split(addr, parts, ":")
                p = parts[n]
                if (p != port) next
                host = substr(addr, 1, length(addr) - length(p) - 1)
                if (bind == "0.0.0.0" || host == bind || host == "0.0.0.0" || host == "*" || host == "[::]") {
                    found = 1
                }
            }
            END { exit !found }
        '; then
        if [[ $FORCE -eq 1 || $DRY_RUN -eq 1 ]]; then
            warn "Порт ${CFG[WEB_BIND]}:${CFG[WEB_PORT]} уже занят"
        else
            die "Порт ${CFG[WEB_BIND]}:${CFG[WEB_PORT]} уже занят. Освободите его или укажите WEB_PORT."
        fi
    fi
}

write_files() {
    local dir="${CFG[INSTALL_DIR]}"
    local tmp_env="$dir/.env.new.$$"
    local tmp_compose="$dir/docker-compose.yml.new.$$"
    local secrets_dir="$dir/secrets"

    mkdir -p "$dir"

    # Пароль не хранится в .env и не виден в docker inspect:
    # он пишется в secrets/web_password (600) и читается контейнером из /run/secrets.
    if [[ -n "${CFG[WEB_PASSWORD]:-}" ]]; then
        install -d -m 700 "$secrets_dir"
        ( umask 077 && printf '%s' "${CFG[WEB_PASSWORD]}" > "$secrets_dir/web_password" )
        chmod 600 "$secrets_dir/web_password"
        CFG[WEB_PASSWORD]=""
        CFG[WEB_PASSWORD_FILE]="/run/secrets/web_password"
    fi

    ( umask 077 && render_env > "$tmp_env" )
    chmod 600 "$tmp_env"
    render_compose > "$tmp_compose"
    chmod 644 "$tmp_compose"

    if [[ -f "$dir/.env" ]]; then
        cp -a "$dir/.env" "$dir/.env.bak.$(date +%Y%m%d-%H%M%S)"
    fi
    mv -f "$tmp_env" "$dir/.env"
    mv -f "$tmp_compose" "$dir/docker-compose.yml"
    if [[ -f "$SCRIPT_DIR/install-router.sh" \
        && ! "$SCRIPT_DIR/install-router.sh" -ef "$dir/install-router.sh" ]]; then
        cp -f "$SCRIPT_DIR/install-router.sh" "$dir/install-router.sh"
        chmod 755 "$dir/install-router.sh"
    fi
}

stop_old() {
    local dir="${CFG[INSTALL_DIR]}"
    if [[ -f "$dir/docker-compose.yml" ]] && command -v docker >/dev/null 2>&1; then
        log "Останавливаю старый стек в $dir"
        ( cd "$dir" && "${COMPOSE[@]}" down --remove-orphans ) \
            || warn "docker compose down завершился с ошибкой"
    fi
    if command -v docker >/dev/null 2>&1 \
        && docker inspect "${CFG[CONTAINER_NAME]}" >/dev/null 2>&1; then
        log "Удаляю контейнер ${CFG[CONTAINER_NAME]}"
        docker rm -f "${CFG[CONTAINER_NAME]}" >/dev/null
    fi
}

wait_health() {
    local i state health
    for i in $(seq 1 30); do
        state="$(docker inspect -f '{{.State.Status}}' "${CFG[CONTAINER_NAME]}" 2>/dev/null || true)"
        health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
            "${CFG[CONTAINER_NAME]}" 2>/dev/null || true)"
        if [[ "$state" == "running" && ( "$health" == "healthy" || "$health" == "none" ) ]]; then
            return 0
        fi
        if [[ "$state" == "exited" || "$state" == "dead" ]]; then
            break
        fi
        sleep 2
    done
    docker logs --tail 80 "${CFG[CONTAINER_NAME]}" 2>&1 || true
    return 1
}

finish() {
    local dir="${CFG[INSTALL_DIR]}"
    printf '\n'
    log "Готово"
    ( cd "$dir" && "${COMPOSE[@]}" ps ) || true
    printf '\n'
    printf 'UI:      http://%s:%s\n' "${CFG[WEB_BIND]}" "${CFG[WEB_PORT]}"
    printf 'Логин:   %s\n' "${CFG[WEB_USER]}"
    if [[ $GENERATED_PASSWORD -eq 1 ]]; then
        printf 'Пароль:  %s\n' "${CFG[WEB_PASSWORD]}"
    else
        printf 'Пароль:  см. %s/.env\n' "$dir"
    fi
    printf 'Логи:    cd %s && sudo docker compose logs -f\n' "$dir"
    if [[ "$IMAGE_TAR" == /tmp/* ]]; then
        printf '\nПосле проверки можно удалить bundle: rm -rf %s\n' "$(dirname "$IMAGE_TAR")"
    fi
}

# --- main ---------------------------------------------------------------

if [[ -z "$ENV_FILE" ]]; then
    ENV_FILE="$SCRIPT_DIR/install.env"
elif [[ "$ENV_FILE" != /* ]]; then
    ENV_FILE="$PWD/$ENV_FILE"
fi

if [[ -f "$ENV_FILE" ]]; then
    log "Читаю $ENV_FILE"
    load_env "$ENV_FILE"
elif [[ -t 0 ]]; then
    warn "Файл $ENV_FILE не найден — спрашиваю параметры."
    prompt_config
else
    die "Не найден $ENV_FILE. Соберите bundle на Windows или укажите --env."
fi

if [[ -n "$INSTALL_DIR" ]]; then
    CFG[INSTALL_DIR]="$INSTALL_DIR"
fi

set_default IMAGE_NAME "zapret2-web:latest"
set_default CONTAINER_NAME "zapret2-web"
set_default COMPOSE_PROJECT_NAME "${CFG[CONTAINER_NAME]}"
set_default WEB_BIND "$(detect_bind_ip)"
set_default WEB_PORT "8090"
set_default WEB_USER "admin"
set_default ZAPRET_SERVICE "zapret2"
set_default CONTROL_MODE "nsenter"
set_default CONTROL_TIMEOUT "20"
set_default ZAPRET_CONFIG_PATH "/host/opt/zapret2/config"
set_default ZAPRET_BIN "/opt/zapret2/nfq2/nfqws2"
set_default ZAPRET_DATA_ROOT "/var/lib/zapret2"
set_default ZAPRET_INSTALL_DIR "/opt/zapret2"
set_default ZAPRET_BACKUP_ROOT "/host/var/backups/zapret2"
set_default ZAPRET_UPDATE_TIMEOUT "180"
set_default INSTALL_DIR "/opt/zapret2-web"
set_default TARGET_PLATFORM "$(host_platform)"
set_default APP_VERSION "unknown"

INSTALL_DIR="${CFG[INSTALL_DIR]}"
resolve_image

validate_config
check_docker
print_summary

if [[ -f "${CFG[ZAPRET_DATA_ROOT]}/managed/auth.json" ]]; then
    warn "Найден ${CFG[ZAPRET_DATA_ROOT]}/managed/auth.json — он имеет приоритет над WEB_PASSWORD в .env."
fi

if [[ $DRY_RUN -eq 1 ]]; then
    check_bind_ip
    check_port
    printf 'Сгенерированный docker-compose.yml:\n\n'
    render_compose
    printf '\nСгенерированный .env (пароль скрыт):\n\n'
    render_env | sed "s/^WEB_PASSWORD=.*/WEB_PASSWORD='********'/"
    exit 0
fi

if [[ $ASSUME_YES -eq 0 ]]; then
    read -rp "Установить/обновить zapret2-web в ${CFG[INSTALL_DIR]}? [y/N] " answer
    [[ "$answer" =~ ^([Yy]|[Дд]|[Yy][Ee][Ss]|[Дд][Аа])$ ]] || die "отменено"
fi

log "Загружаю образ из $IMAGE_TAR"
docker load -i "$IMAGE_TAR"
docker image inspect "${CFG[IMAGE_NAME]}" >/dev/null 2>&1 \
    || die "После docker load образ ${CFG[IMAGE_NAME]} не найден"

prepare_host_dirs
check_bind_ip
stop_old
check_port
write_files

log "Запускаю контейнер"
( cd "${CFG[INSTALL_DIR]}" && "${COMPOSE[@]}" up -d --no-build --remove-orphans )

if ! wait_health; then
    die "Контейнер не стал healthy. Смотрите логи выше."
fi

if command -v curl >/dev/null 2>&1; then
    health_host="${CFG[WEB_BIND]}"
    [[ "$health_host" == "0.0.0.0" ]] && health_host="127.0.0.1"
    if ! curl -fsS --noproxy '*' --max-time 5 "http://${health_host}:${CFG[WEB_PORT]}/api/health" >/dev/null; then
        warn "HTTP healthcheck не прошёл (возможно, UI слушает другой интерфейс)."
    fi
fi

finish
