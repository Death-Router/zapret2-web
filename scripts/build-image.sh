#!/usr/bin/env bash
# Build a PROD bundle for zapret2-web on Linux.
#
# Creates:
#   <output>/zapret2-web-<tag>-<platform>.tar
#   <output>/install.env
#   <output>/install-router.sh
#   <output>/README.txt
#   <output>/SHA256SUMS
#   <output>/zapret2-web-prod-<version>-<platform>.tar.gz
#   <output>/zapret2-web-prod-<version>-<platform>.tar.gz.sha256
#
# The archive is the minimal deployment artifact: image tar + installer +
# parameters + checksums. No source code is included.
set -euo pipefail

SELF_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd -- "$SELF_DIR/.." && pwd)

OUTPUT=${OUTPUT:-}
PLATFORM=${PLATFORM:-}
IMAGE=${IMAGE:-}
CONTAINER_NAME=${CONTAINER_NAME:-}
INSTALL_DIR=${INSTALL_DIR:-}
WEB_BIND=${WEB_BIND:-}
WEB_PORT=${WEB_PORT:-}
WEB_USER=${WEB_USER:-}
WEB_PASSWORD=${WEB_PASSWORD:-}
ZAPRET_SERVICE=${ZAPRET_SERVICE:-}
CONTROL_MODE=${CONTROL_MODE:-}
CONTROL_TIMEOUT=${CONTROL_TIMEOUT:-}
ZAPRET_CONFIG_PATH=${ZAPRET_CONFIG_PATH:-}
ZAPRET_BIN=${ZAPRET_BIN:-}
ZAPRET_DATA_ROOT=${ZAPRET_DATA_ROOT:-}
ZAPRET_INSTALL_DIR=${ZAPRET_INSTALL_DIR:-}
ZAPRET_BACKUP_ROOT=${ZAPRET_BACKUP_ROOT:-}
ZAPRET_UPDATE_TIMEOUT=${ZAPRET_UPDATE_TIMEOUT:-}

INTERACTIVE=1
ASSUME_YES=0
DO_INSTALL=0
FORCE=0
STAGE=""

usage() {
    cat <<'EOF'
Сборка PROD-архива zapret2-web на Linux.

Использование:
  bash scripts/build-image.sh [опции]

Опции:
  --output DIR       каталог для образа и архива (по умолчанию ./dist)
  --platform P       linux/amd64, linux/arm64 или linux/arm/v7
  --image NAME       имя/тег образа (по умолчанию zapret2-web:latest)
  --non-interactive  не задавать вопросы, брать значения из окружения
  --install          после сборки запустить install-router.sh на этой машине
  --yes, -y          не спрашивать подтверждение
  --force            перезаписать существующие файлы
  -h, --help         эта справка

Для --non-interactive обязателен WEB_PASSWORD. Остальные значения можно
передать переменными окружения (WEB_BIND, WEB_PORT, INSTALL_DIR и т.д.).
EOF
}

log()  { printf '==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --output) [[ $# -ge 2 ]] || die "--output требует значение"; OUTPUT=$2; shift 2 ;;
        --platform) [[ $# -ge 2 ]] || die "--platform требует значение"; PLATFORM=$2; shift 2 ;;
        --image) [[ $# -ge 2 ]] || die "--image требует значение"; IMAGE=$2; shift 2 ;;
        --non-interactive) INTERACTIVE=0; shift ;;
        --install) DO_INSTALL=1; shift ;;
        --yes|-y) ASSUME_YES=1; shift ;;
        --force) FORCE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Неизвестная опция: $1 (см. --help)" ;;
    esac
done

cleanup() {
    if [[ -n "$STAGE" && -d "$STAGE" ]]; then
        rm -rf "$STAGE"
    fi
}
trap cleanup EXIT INT TERM

detect_bind_ip() {
    local ip=""
    if command -v ip >/dev/null 2>&1; then
        ip="$(ip -4 -o addr show scope global 2>/dev/null \
            | awk '$4 ~ /^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)/ {
                sub(/\/.*/, "", $4); print $4; exit
            }' || true)"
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

ask() {
    local var=$1 label=$2 default=$3 current value
    current="${!var:-$default}"
    if [[ $INTERACTIVE -eq 0 ]]; then
        printf -v "$var" '%s' "$current"
        return
    fi
    read -rp "$label [$current]: " value
    [[ -n "$value" ]] || value="$current"
    printf -v "$var" '%s' "$value"
}

ask_password() {
    local value="" confirm="" generated=0
    if [[ -n "$WEB_PASSWORD" ]]; then
        if [[ $INTERACTIVE -eq 0 ]]; then
            return
        fi
        read -rsp "Новый WEB_PASSWORD (Enter — оставить текущий): " value
        printf '\n'
        [[ -n "$value" ]] || return
    else
        [[ $INTERACTIVE -eq 0 ]] && die "Для --non-interactive задайте WEB_PASSWORD"
        read -rsp "Пароль WEB_PASSWORD (Enter — сгенерировать): " value
        printf '\n'
        if [[ -z "$value" ]]; then
            value="$(gen_password)"
            generated=1
            printf 'Сгенерирован пароль WEB_PASSWORD: %s\n' "$value"
        fi
    fi
    if [[ $generated -eq 0 ]]; then
        read -rsp "Повторите пароль: " confirm
        printf '\n'
        [[ "$value" == "$confirm" ]] || die "Пароли не совпадают"
    fi
    WEB_PASSWORD="$value"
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
    local key=$1 value=$2 under_host=${3:-0}
    [[ "$value" =~ ^/[A-Za-z0-9._/+@-]+$ ]] \
        || die "$key: нужен абсолютный Linux-путь без пробелов"
    [[ "$value" != *"/../"* && "$value" != *"/.." && "$value" != "../"* ]] \
        || die "$key: путь не должен содержать .."
    if [[ "$under_host" == 1 && "$value" != /host && "$value" != /host/* ]]; then
        die "$key: должен быть внутри /host"
    fi
}

validate_int() {
    local key=$1 value=$2 min=$3 max=$4
    [[ "$value" =~ ^[0-9]+$ ]] || die "$key: нужно целое число"
    (( 10#$value >= min && 10#$value <= max )) \
        || die "$key: допустимый диапазон $min..$max"
}

# --- prompts ------------------------------------------------------------

OUTPUT_DEFAULT="$ROOT/dist"
ask OUTPUT "Каталог для образа и архива" "$OUTPUT_DEFAULT"
ask PLATFORM "Платформа" "linux/amd64"
ask IMAGE "Имя образа" "zapret2-web:latest"
ask CONTAINER_NAME "Имя контейнера" "zapret2-web"
ask INSTALL_DIR "Каталог установки на роутере" "/opt/zapret2-web"
ask WEB_BIND "LAN IPv4 для UI" "$(detect_bind_ip)"
ask WEB_PORT "Порт UI" "8090"
ask WEB_USER "Логин UI" "admin"
ask_password
ask ZAPRET_SERVICE "systemd-сервис zapret2" "zapret2"
ask CONTROL_MODE "CONTROL_MODE" "nsenter"
ask CONTROL_TIMEOUT "CONTROL_TIMEOUT, секунды" "20"
ask ZAPRET_CONFIG_PATH "Конфиг (путь в контейнере)" "/host/opt/zapret2/config"
ask ZAPRET_BIN "nfqws2 (путь на хосте)" "/opt/zapret2/nfq2/nfqws2"
ask ZAPRET_DATA_ROOT "Каталог данных" "/var/lib/zapret2"
ask ZAPRET_INSTALL_DIR "Каталог установки zapret2" "/opt/zapret2"
ask ZAPRET_BACKUP_ROOT "Каталог бэкапов (путь в контейнере)" "/host/var/backups/zapret2"
ask ZAPRET_UPDATE_TIMEOUT "Таймаут обновления, секунды" "180"

# --- validation ---------------------------------------------------------

[[ "$PLATFORM" =~ ^linux/(amd64|arm64|arm/v7)$ ]] \
    || die "PLATFORM: linux/amd64, linux/arm64 или linux/arm/v7"
[[ "$CONTROL_MODE" =~ ^(auto|nsenter|systemctl|mock)$ ]] \
    || die "CONTROL_MODE: auto, nsenter, systemctl или mock"
[[ "$IMAGE" =~ ^[A-Za-z0-9][A-Za-z0-9._/:@-]*$ ]] \
    || die "IMAGE: недопустимое имя образа"
[[ "$CONTAINER_NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] \
    || die "CONTAINER_NAME: недопустимое имя"
[[ "$WEB_USER" =~ ^[A-Za-z0-9._-]{1,64}$ ]] \
    || die "WEB_USER: недопустимое имя"
[[ "$WEB_PASSWORD" != *"'"* && "$WEB_PASSWORD" != *$'\n'* && "$WEB_PASSWORD" != *$'\r'* ]] \
    || die "WEB_PASSWORD: без одинарных кавычек и переводов строки"
(( ${#WEB_PASSWORD} >= 5 && ${#WEB_PASSWORD} <= 12 )) \
    || die "WEB_PASSWORD: от 5 до 12 символов"
[[ "$ZAPRET_SERVICE" =~ ^[A-Za-z0-9@_.:-]+$ ]] \
    || die "ZAPRET_SERVICE: недопустимое имя сервиса"
validate_ipv4 "$WEB_BIND" || die "WEB_BIND: нужен IPv4-адрес"
validate_int WEB_PORT "$WEB_PORT" 1 65535
validate_int CONTROL_TIMEOUT "$CONTROL_TIMEOUT" 1 3600
validate_int ZAPRET_UPDATE_TIMEOUT "$ZAPRET_UPDATE_TIMEOUT" 10 3600

validate_path INSTALL_DIR "$INSTALL_DIR"
validate_path ZAPRET_INSTALL_DIR "$ZAPRET_INSTALL_DIR"
validate_path ZAPRET_BIN "$ZAPRET_BIN"
validate_path ZAPRET_DATA_ROOT "$ZAPRET_DATA_ROOT"
validate_path ZAPRET_CONFIG_PATH "$ZAPRET_CONFIG_PATH" 1
validate_path ZAPRET_BACKUP_ROOT "$ZAPRET_BACKUP_ROOT" 1

[[ "$INSTALL_DIR" != "/" ]] || die "INSTALL_DIR не может быть /"
if [[ "$INSTALL_DIR" == "$ZAPRET_INSTALL_DIR" || "$INSTALL_DIR" == "$ZAPRET_INSTALL_DIR"/* ]]; then
    die "INSTALL_DIR не должен совпадать с каталогом zapret2 или быть внутри него"
fi
[[ "$ZAPRET_DATA_ROOT" != /host && "$ZAPRET_DATA_ROOT" != /host/* ]] \
    || die "ZAPRET_DATA_ROOT: укажите путь внутри контейнера, обычно /var/lib/zapret2"
[[ "$WEB_BIND" != "0.0.0.0" ]] \
    || warn "WEB_BIND=0.0.0.0 — UI будет доступен со всех интерфейсов."

if command -v docker >/dev/null 2>&1; then
    docker info >/dev/null 2>&1 \
        || die "Docker daemon недоступен. Запустите Docker и проверьте доступ."
else
    die "Docker не найден в PATH."
fi
command -v tar >/dev/null 2>&1 || die "Не найден tar."
command -v sha256sum >/dev/null 2>&1 || die "Не найден sha256sum."

# Абсолютный путь без создания каталога: каталог появится только после подтверждения.
if command -v realpath >/dev/null 2>&1; then
    OUTPUT="$(realpath -m -- "$OUTPUT")"
else
    mkdir -p "$OUTPUT"
    OUTPUT="$(cd "$OUTPUT" && pwd)"
fi

APP_VERSION="$(sed -n 's/.*FastAPI(.*version="\([^"]*\)".*/\1/p' "$ROOT/app/main.py" | head -1)"
[[ -n "$APP_VERSION" ]] || APP_VERSION="dev"
SAFE_VERSION="${APP_VERSION//[^A-Za-z0-9_.-]/_}"
SAFE_PLATFORM="${PLATFORM//\//-}"

TAG="${IMAGE##*:}"
if [[ "$TAG" == "$IMAGE" || "$TAG" == */* ]]; then
    TAG="latest"
fi
SAFE_TAG="${TAG//[^A-Za-z0-9_.-]/_}"
IMAGE_ARCHIVE_NAME="zapret2-web-$SAFE_TAG-$SAFE_PLATFORM.tar"
IMAGE_TAR="$OUTPUT/$IMAGE_ARCHIVE_NAME"
BUNDLE_NAME="zapret2-web-prod-$SAFE_VERSION-$SAFE_PLATFORM"
ARCHIVE_NAME="$BUNDLE_NAME.tar.gz"
ARCHIVE_PATH="$OUTPUT/$ARCHIVE_NAME"

if [[ -e "$IMAGE_TAR" && $FORCE -eq 0 ]]; then
    die "Файл уже существует: $IMAGE_TAR (используйте --force)"
fi
if [[ -e "$ARCHIVE_PATH" && $FORCE -eq 0 ]]; then
    die "Архив уже существует: $ARCHIVE_PATH (используйте --force)"
fi

printf '\n'
printf 'Установка:  %s\n' "$INSTALL_DIR"
printf 'Образ:      %s (%s)\n' "$IMAGE" "$PLATFORM"
printf 'UI:         http://%s:%s\n' "$WEB_BIND" "$WEB_PORT"
printf 'Логин:      %s\n' "$WEB_USER"
printf 'Пароль:     ********\n'
printf 'Выход:      %s\n' "$OUTPUT"
printf 'Архив:      %s\n' "$ARCHIVE_NAME"
printf '\n'

if [[ $ASSUME_YES -eq 0 && $INTERACTIVE -eq 1 ]]; then
    read -rp "Собрать образ и архив? [Y/n] " answer
    if [[ -n "$answer" && ! "$answer" =~ ^([Yy]([Ee][Ss])?|[Дд]([Аа])?)$ ]]; then
        log "отменено"
        exit 0
    fi
fi

mkdir -p "$OUTPUT"

# --- build --------------------------------------------------------------

log "Сборка $IMAGE для $PLATFORM"
docker build --platform "$PLATFORM" --provenance=false --sbom=false \
    --build-arg "APP_VERSION=$APP_VERSION" -t "$IMAGE" "$ROOT"

log "Сохранение $IMAGE_ARCHIVE_NAME"
docker save -o "$IMAGE_TAR" "$IMAGE"
IMAGE_SHA256="$(sha256sum "$IMAGE_TAR" | awk '{print $1}')"
printf '    sha256: %s\n' "$IMAGE_SHA256"

cp -f "$SELF_DIR/install-router.sh" "$OUTPUT/install-router.sh"
chmod 755 "$OUTPUT/install-router.sh"
chmod 644 "$IMAGE_TAR"

COMPOSE_PROJECT_NAME="$CONTAINER_NAME"
ENV_PATH="$OUTPUT/install.env"
umask 077
{
    printf '# Сгенерировано scripts/build-image.sh %s\n' "$(date -Is)"
    printf 'APP_VERSION=%s\n' "$APP_VERSION"
    printf 'TARGET_PLATFORM=%s\n' "$PLATFORM"
    printf 'IMAGE_NAME=%s\n' "$IMAGE"
    printf 'IMAGE_ARCHIVE=%s\n' "$IMAGE_ARCHIVE_NAME"
    printf 'IMAGE_SHA256=%s\n' "$IMAGE_SHA256"
    printf 'CONTAINER_NAME=%s\n' "$CONTAINER_NAME"
    printf 'COMPOSE_PROJECT_NAME=%s\n' "$COMPOSE_PROJECT_NAME"
    printf 'INSTALL_DIR=%s\n' "$INSTALL_DIR"
    printf 'WEB_BIND=%s\n' "$WEB_BIND"
    printf 'WEB_PORT=%s\n' "$WEB_PORT"
    printf 'WEB_USER=%s\n' "$WEB_USER"
    printf "WEB_PASSWORD='%s'\n" "$WEB_PASSWORD"
    printf 'ZAPRET_SERVICE=%s\n' "$ZAPRET_SERVICE"
    printf 'CONTROL_MODE=%s\n' "$CONTROL_MODE"
    printf 'CONTROL_TIMEOUT=%s\n' "$CONTROL_TIMEOUT"
    printf 'ZAPRET_CONFIG_PATH=%s\n' "$ZAPRET_CONFIG_PATH"
    printf 'ZAPRET_BIN=%s\n' "$ZAPRET_BIN"
    printf 'ZAPRET_DATA_ROOT=%s\n' "$ZAPRET_DATA_ROOT"
    printf 'ZAPRET_INSTALL_DIR=%s\n' "$ZAPRET_INSTALL_DIR"
    printf 'ZAPRET_BACKUP_ROOT=%s\n' "$ZAPRET_BACKUP_ROOT"
    printf 'ZAPRET_UPDATE_TIMEOUT=%s\n' "$ZAPRET_UPDATE_TIMEOUT"
} > "$ENV_PATH"
chmod 600 "$ENV_PATH"
umask 022

README="$OUTPUT/README.txt"
cat > "$README" <<EOF
zapret2-web: PROD-установка на роутер
=====================================

В комплекте:
  - $IMAGE_ARCHIVE_NAME
  - install.env
  - install-router.sh
  - SHA256SUMS
  - README.txt

Установка из архива:
  1. Проверьте скачанный архив (файл .sha256 лежит рядом с ним):
       sha256sum -c $ARCHIVE_NAME.sha256
  2. Распакуйте и проверьте содержимое:
       tar -xzf $ARCHIVE_NAME
       cd $BUNDLE_NAME
       sha256sum -c SHA256SUMS
  3. Установите:
       sudo bash install-router.sh

Если файлы уже распакованы:
       sha256sum -c SHA256SUMS
       sudo bash install-router.sh

Параметры:
  UI:        http://$WEB_BIND:$WEB_PORT
  Логин:     $WEB_USER
  Пароль:    в install.env (не публикуйте его)
  Установка: $INSTALL_DIR
  Платформа: $PLATFORM
  SHA256:    $IMAGE_SHA256

Проверка:
  cd $INSTALL_DIR && sudo docker compose ps
  cd $INSTALL_DIR && sudo docker compose logs -f

Примечание: install.env содержит пароль. После установки bundle в /tmp
можно удалить.
EOF
chmod 644 "$README"

( cd "$OUTPUT" && sha256sum \
    "$IMAGE_ARCHIVE_NAME" install.env install-router.sh README.txt > SHA256SUMS )

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/zapret2-web-package.XXXXXX")"
mkdir -p "$STAGE/$BUNDLE_NAME"
cp "$OUTPUT/$IMAGE_ARCHIVE_NAME" "$ENV_PATH" \
   "$OUTPUT/install-router.sh" "$README" "$OUTPUT/SHA256SUMS" \
   "$STAGE/$BUNDLE_NAME/"
umask 077
tar -czf "$ARCHIVE_PATH" -C "$STAGE" "$BUNDLE_NAME"
rm -rf "$STAGE"
STAGE=""
chmod 600 "$ARCHIVE_PATH"
umask 022
ARCHIVE_SHA256="$(sha256sum "$ARCHIVE_PATH" | awk '{print $1}')"
( cd "$OUTPUT" && printf '%s  %s\n' "$ARCHIVE_SHA256" "$ARCHIVE_NAME" > "$ARCHIVE_NAME.sha256" )
chmod 644 "$OUTPUT/$ARCHIVE_NAME.sha256"

printf '\n'
log "PROD bundle готов"
printf '    архив:  %s\n' "$ARCHIVE_PATH"
printf '    sha256: %s\n' "$ARCHIVE_SHA256"
printf '\n'

if [[ $DO_INSTALL -eq 1 ]]; then
    log "Запуск установщика на этой машине"
    if [[ $EUID -eq 0 ]]; then
        ( cd "$OUTPUT" && bash install-router.sh --yes )
    else
        command -v sudo >/dev/null 2>&1 || die "Для установки нужен root или sudo"
        ( cd "$OUTPUT" && sudo bash install-router.sh --yes )
    fi
fi
