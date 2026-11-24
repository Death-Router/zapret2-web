# zapret2-web

Веб-интерфейс управления сервисом **zapret2** на роутере с Ubuntu.
Умеет: статус, **start / stop / restart**, просмотр **логов**,
редактирование **конфига**, управление **стратегиями nfqws2**,
импорт пресетов (ZIP и синхронизация с GitHub), **списки**, **бэкапы**,
**обновление zapret2** и **смену пароля**.
Приложение работает в Docker-контейнере на том же роутере.
Текущая версия: **0.9.0**.

## Требования

- Ubuntu 22.04+ (проверено на 26.04 `resolute`, kernel 7.x);
- Docker Engine + compose plugin;
- установленный systemd-сервис `zapret2`;
- root-доступ (управление сервисом и привилегированный контейнер).

## Как это устроено

```
┌─────────────────────── Docker ───────────────────────┐
│  zapret2-web (FastAPI + статические JS/CSS)          │
│    privileged + pid: host                            │
│         │                                            │
│         │ nsenter -t 1 -m -u -i -n -p -- systemctl   │
└─────────┼────────────────────────────────────────────┘
          ▼
   systemd хоста (PID 1)  ──►  zapret2.service
```

- `privileged: true` и `pid: host` дают контейнеру доступ к PID 1 хоста.
- `nsenter` входит в пространства имён хоста и вызывает хостовый `systemctl`.
- Корень хоста смонтирован в `/host` — через него приложение читает и пишет
  конфиг, стратегии, списки и обновляет zapret2.
- Порт публикуется **только на LAN-адресе** (`WEB_BIND`), а не на `0.0.0.0`:
  у роутера может быть публичный интерфейс.

## Где хранятся данные

Управляемые файлы лежат в **`/var/lib/zapret2`** — вне каталога установки
`/opt/zapret2`:

```
/var/lib/zapret2/
  lua/  bin/  lists/     # ассеты пресетов
    .backups/ .trash/    # бэкапы и удалённые списки
  presets/*.txt          # пресеты (140 встроенных + импортированные)
  managed/state.json     # активный пресет
  managed/auth.json      # пароль, сохранённый через UI (600)
  managed/trash/         # удалённые пресеты
  update/                # временная распаковка релиза (удаляется)
```

Полные архивы данных и копии конфига лежат в `/var/backups/zapret2`;
там же — бэкапы установки `zapret2-*.tar.gz` и старые unit-файлы.

Каталог монтируется в контейнер по тому же пути и **переживает обновление
zapret2**. Старые `/share/zapret` и `/share/zapret2` оставлены как резервные
копии; приложение их больше не использует.

## Установка Docker (Ubuntu, официальный репозиторий)

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin
```

Изменения firewall перед установкой Docker полезно сохранить:

```bash
sudo nft list ruleset > /root/nft-before-docker.ruleset
```

## Деплой

```bash
sudo install -d -o "$USER" -g "$USER" /opt/zapret2-web
# скопировать файлы проекта в /opt/zapret2-web
cd /opt/zapret2-web

cp .env.example .env
nano .env            # задать WEB_PASSWORD (5–12 символов), проверить WEB_BIND и ZAPRET_SERVICE

sudo docker compose up -d --build
```

Открыть: `http://<LAN-IP>:<WEB_PORT>` (логин/пароль из `.env` или
изменённый через UI). На текущем роутере: `http://192.168.10.1:8090`.

Проверка:

```bash
sudo docker compose ps
sudo docker compose logs -f
curl -u admin:пароль http://192.168.10.1:8090/api/status
```

### PROD-архив: сборка и установка

Собирается минимальный deployment-архив: только образ, установщик,
параметры и контрольные суммы. Исходники в архив не попадают.

**Windows:**

```powershell
.\scripts\build-image.ps1
```

Скрипт спросит роутер, SSH-пользователя/ключ, платформу, имя образа,
LAN-IP и порт UI, логин и пароль, пути zapret2, каталог данных и бэкапов.
Пароль можно ввести или сгенерировать. В `dist/` появятся:

- `zapret2-web-prod-<version>-<platform>.tar.gz` — готовый PROD-архив;
- `.tar.gz.sha256` — SHA-256 архива;
- `zapret2-web-*.tar` — образ для `docker load`;
- `install.env` — параметры (включая пароль и SHA-256 образа);
- `install-router.sh` — Linux-установщик;
- `README.txt`, `SHA256SUMS`.

Пароль: **5–12 символов**, любые символы кроме `'`, CR и LF. Так он
безопасно хранится в `.env` без экранирования. Для уже работающего роутера
пароль из `.env` принимается как есть; сменить его можно в UI.

Сразу загрузить и установить без ручного копирования:

```powershell
.\scripts\build-image.ps1 -Upload
```

Автоматический режим:

```powershell
$env:WEB_PASSWORD = "..."
.\scripts\build-image.ps1 -NonInteractive -Upload
```

**Linux:**

```bash
bash scripts/build-image.sh
```

Скрипт задаёт те же вопросы и создаёт тот же PROD-архив. Без вопросов:

```bash
WEB_PASSWORD='...' bash scripts/build-image.sh \
  --non-interactive --output dist
```

Если сборка идёт прямо на роутере, можно сразу установить:

```bash
sudo WEB_PASSWORD='...' bash scripts/build-image.sh \
  --non-interactive --install
```

`--install` запускает `install-router.sh` из собранного bundle на этой же
машине. Для сборки нужен Docker; на медленном канале образ лучше собирать
на быстрой Windows/Linux-машине.

**Установка на роутер из архива:**

```bash
sha256sum -c zapret2-web-prod-<version>-<platform>.tar.gz.sha256
tar -xzf zapret2-web-prod-<version>-<platform>.tar.gz
cd zapret2-web-prod-<version>-<platform>
sha256sum -c SHA256SUMS
sudo bash install-router.sh
```

Установщик:

- проверяет SHA-256 образа из `install.env` до `docker load`;
- проверяет Docker, IP, порт, архитектуру и пути;
- создаёт `/opt/zapret2-web/.env` и `docker-compose.yml`;
- сохраняет старый `.env` как `.env.bak.*`;
- запускает контейнер и ждёт `healthy`.

Проверка без изменений:

```bash
sudo bash install-router.sh --dry-run
```

Альтернатива без архива — скопировать `install.env`, `install-router.sh` и
`zapret2-web-*.tar` в `/tmp/zapret2-web-bundle` и запустить
`sudo bash install-router.sh`.

`dist/` содержит пароль в `install.env` и добавлен в `.gitignore`.

### Медленный Docker Hub

В некоторых регионах Docker Hub отдаёт слои очень медленно (десятки КБ/с),
и сборка на роутере может занять десятки минут. Обход — собрать образ на
быстрой машине и перенести по LAN:

```powershell
# на Windows (кэш Docker Desktop обычно уже содержит базовый образ)
docker build -t zapret2-web:latest .
docker save -o zapret2-web.tar zapret2-web:latest
scp zapret2-web.tar <user>@<router-ip>:/tmp/
```

```bash
# на роутере
sudo docker load -i /tmp/zapret2-web.tar
rm /tmp/zapret2-web.tar
cd /opt/zapret2-web && sudo docker compose up -d --no-build
```

Готовый скрипт для быстрого повторного деплоя уже настроенного роутера:
`scripts/deploy-image.ps1`. Для новой установки с опросом параметров
используйте `scripts/build-image.ps1` + `scripts/install-router.sh` (см. выше).

## Переменные окружения

| Переменная         | По умолчанию    | Описание                                                        |
|--------------------|-----------------|-----------------------------------------------------------------|
| `ZAPRET_SERVICE`   | `zapret2`       | Имя systemd-юнита (`zapret2`, `zapret`, `zapret2.service`, …)    |
| `CONTROL_MODE`     | `nsenter`       | `auto` / `nsenter` / `systemctl` / `mock`. `auto` без systemd падает с ошибкой — `mock` только явно |
| `CONTROL_TIMEOUT`  | `20`            | Таймаут одной команды `systemctl`, секунды                      |
| `WEB_BIND`         | `192.168.10.1`  | Адрес публикации порта (только LAN)                             |
| `WEB_PORT`         | `8080`          | Порт на хосте (если 8080 занят — укажите другой, например `8090`) |
| `WEB_USER`         | `admin`         | Логин HTTP Basic Auth                                           |
| `WEB_PASSWORD`     | —               | Пароль (обязателен, если нет `WEB_PASSWORD_FILE` или `managed/auth.json`). Для новой установки — 5–12 символов |
| `WEB_PASSWORD_FILE` | —              | Путь к файлу с паролем внутри контейнера (не виден в `docker inspect`) |
| `WEB_AUTH_DISABLED` | —              | `1` — отключить авторизацию явно (небезопасно, только изолированная сеть) |
| `ZAPRET_CONFIG_PATH` | `/host/opt/zapret2/config` | Активный конфиг внутри контейнера                  |
| `ZAPRET_BIN`       | `/opt/zapret2/nfq2/nfqws2` | Бинарник для определения версии (путь на хосте)    |
| `ZAPRET_INSTALL_DIR` | `/opt/zapret2` | Каталог установки zapret2 на хосте (для обновления)           |
| `ZAPRET_UPDATE_TIMEOUT` | `180`     | Таймаут скачивания релиза, секунды                              |
| `ZAPRET_DATA_ROOT` | `/var/lib/zapret2` | Каталог данных (lua/bin/lists/presets) для конвертера пресетов       |
| `ZAPRET_BACKUP_ROOT` | `/host/var/backups/zapret2` | Бэкапы (в контейнере; на хосте `/var/backups/zapret2`) |

Имя юнита можно уточнить на роутере:

```bash
systemctl list-units --type=service | grep -i zapret
```

## API

| Метод | Путь                     | Описание                          |
|-------|--------------------------|-----------------------------------|
| GET   | `/`                      | Веб-интерфейс                     |
| GET   | `/api/health`            | Healthcheck (без авторизации)     |
| GET   | `/api/status`            | Состояние сервиса                 |
| POST  | `/api/service/start`     | Запустить                         |
| POST  | `/api/service/stop`      | Остановить                        |
| POST  | `/api/service/restart`   | Перезапустить                     |
| POST  | `/api/auth/password`     | Сменить пароль (5–12 символов)    |
| GET   | `/api/logs?lines=300`    | Последние строки журнала сервиса  |
| GET   | `/api/config`            | Прочитать активный конфиг         |
| PUT   | `/api/config`            | Сохранить конфиг (бэкап + `sh -n`)|
| GET   | `/api/config/schema`     | Параметры по группам для UI       |
| PUT   | `/api/config/values`     | Изменить выбранные параметры      |
| GET   | `/api/strategies`        | Список стратегий nfqws2           |
| PUT   | `/api/strategies`        | Сохранить стратегии (+ порты)     |
| POST  | `/api/strategies/validate` | Проверить стратегии через dry-run |
| GET   | `/api/presets`           | Список пресетов и источники GitHub |
| GET   | `/api/presets/{name}`    | Пресет, ассеты, missing           |
| PUT   | `/api/presets/{name}`    | Сохранить .txt                    |
| DELETE| `/api/presets/{name}`    | Удалить пресет                    |
| POST  | `/api/presets/copy`      | Копировать пресет                 |
| GET   | `/api/presets/sources`   | Источники GitHub для синхронизации |
| POST  | `/api/presets/sync`      | Скачать и импортировать пресеты из GitHub |
| POST  | `/api/presets/import`    | Импорт ZIP (presets + ассеты)     |
| POST  | `/api/presets/preview`   | Конвертация + dry-run + Lua init  |
| POST  | `/api/presets/apply`     | Применить пресет                  |
| POST  | `/api/presets/convert`   | Конвертировать одиночный .txt     |
| GET   | `/api/lists`             | Список hostlist/ipset файлов      |
| GET   | `/api/lists/{name}`      | Содержимое + валидация            |
| PUT   | `/api/lists/{name}`      | Сохранить (бэкап + проверка)      |
| POST  | `/api/lists/validate`    | Проверить строки                  |
| POST  | `/api/lists`             | Создать список                    |
| POST  | `/api/lists/copy`        | Копировать список                 |
| DELETE| `/api/lists/{name}`      | Удалить в `.trash`                |
| GET   | `/api/backups`           | Список бэкапов и корзин           |
| POST  | `/api/backups/config`    | Создать бэкап конфига             |
| POST  | `/api/backups/config/restore` | Восстановить конфиг          |
| POST  | `/api/backups/config-archive/restore` | Восстановить config-архив |
| POST  | `/api/backups/preset/restore` | Восстановить пресет из trash |
| POST  | `/api/backups/list/restore` | Восстановить список           |
| POST  | `/api/backups/data`      | Создать data-архив                |
| POST  | `/api/backups/data/restore` | Восстановить данные            |
| GET   | `/api/version`           | Версии zapret2-web/zapret2, пользователь, auth |
| GET   | `/api/update/check`      | Проверить обновления на GitHub    |
| GET   | `/api/update/status`     | Состояние последнего обновления   |
| POST  | `/api/update`            | Запустить обновление в фоне: `202`, `409` если уже идёт (нужно `UPDATE`). Ход — в `/api/update/status` |

Пример:

```bash
curl -u admin:пароль -X POST http://192.168.10.1:8090/api/service/restart
```

Ответ `/api/status`:

```json
{
  "service": "zapret2",
  "mode": "nsenter",
  "state": "active",
  "sub_state": "running",
  "unit_file_state": "enabled",
  "active_since": "Sun 2026-11-22 10:00:00 MSK",
  "checked_at": "2026-11-22T07:00:00+00:00"
}
```

## Шапка

Слева: логотип **Z2W**, **zapret2 web-control**, версия **zapret2-web** и
версия **zapret2**. В центре — блок **Статус** с бейджем состояния и кнопками
запуска, остановки и перезапуска, а также **Автозапуск**, **Активен**,
**Режим**. Справа — **Проверить обновления** и **Обновить / Переустановить**.

В шапке и на панели «Настройки» есть кнопка **Пароль**: текущий пароль,
новый (5–12 символов) и подтверждение.

На узких экранах метрики переносятся под бренд, но остаются в шапке над
вкладками.

Вкладки: **Журнал**, **Настройки**, **Логи**.

Разделы **Параметры**, **Стратегии**, **Пресеты**, **Списки** и **Бэкапы**
открываются встроенно под панелью кнопок, без модальных окон (в коде это
встроенные `view`). Параметры,
стратегии, пресеты, списки и бэкапы выводятся карточками в 1–3 колонки.

## Логи

Вкладка «Логи» показывает `journalctl -u zapret2` (по умолчанию 300 строк,
до 2000) с автообновлением раз в 5 секунд.

## Редактирование конфига

Вкладка «Настройки» показывает встроенный раздел **Параметры**: 50 параметров
сгруппированы по вкладкам (Основное, Сеть, nfqws2, Стратегии, Списки и ipset,
Маркировка и хуки). Для каждого параметра есть тип (переключатель, число,
список, порты, hex, текст), подсказка и оригинальное описание из
`config.default` репозитория zapret2. Поля выводятся в несколько колонок.

- Комментарии, порядок и форматирование конфига сохраняются: меняются только
  значения выбранных параметров.
- Закомментированные параметры можно включить галочкой «включён», активные
  необязательные — выключить.
- Перед записью создаётся `config.bak.YYYYMMDD-HHMMSS` (хранится 10 последних).
- Содержимое проверяется через `sh -n`; при синтаксической ошибке запись
  отклоняется (`400`).
- Запись атомарная (temp + `rename`), права `600`.
- «Применить» сохраняет конфиг и перезапускает сервис; «Сохранить» — только файл.
- Raw-конфиг открывается отдельной вкладкой **raw редактор** внутри «Параметров».

## Стратегии nfqws2

Кнопка **☰ Стратегии** на вкладке «Настройки» открывает встроенный раздел
(без модального окна):

- список всех блоков `--new` из `NFQWS2_OPT` с именем, фильтрами, hostlist/ipset
  и числом desync;
- поиск по имени, портам и содержимому;
- **создать / копировать / удалить / изменить**, менять порядок стрелками;
- имя хранится отдельно от опций, строка `--name=` добавляется автоматически;
- редактирование — raw-опции (одна на строку) + кнопка **Проверить**;
- **Применить** сохраняет и перезапускает zapret2, **Сохранить** — только файл.

### Проверка до записи

Перед сохранением бэкенд запускает на хосте `nfqws2 --dry-run` с опциями
в аргументах командной строки (как это делает init-скрипт сервиса):

```bash
nfqws2 --dry-run --qnum=9999 --lua-init=... <опции...>
```

`--name` из проверки убираются (в имени могут быть пробелы), добавляется
`--lua-init=.../zapret-lib.lua`. Проверяются опции и доступность blob/lists.
Предпросмотр пресета дополнительно запускает Lua init
(`nfqws2 --intercept=0`); проверка стратегий — только dry-run. При ошибке
запись отклоняется (`400`), конфиг не меняется.

### Импорт виндового пресета

- кнопка **⬆ Импорт пресета** (или drag&drop `.txt` на неё);
- пресет конвертируется встроенным `tools/zapret-preset-import`
  (проект `Death-Router/ppe-tracker`, вендорен с attribution);
  локальные исправления описаны в `tools/zapret-preset-import/PATCHES.md`,
  регрессионные тесты — `scripts/test-preset-converter.sh`;
- показывается предпросмотр: число стратегий, порты, отчёт конвертера;
- **Заменить все стратегии**: глобальные `--lua-init`/`--blob` берутся из
  пресета, `NFQWS2_PORTS_TCP/UDP` **объединяются** с текущими (keepalive не
  трогаются);
- дальше можно отредактировать список и нажать **Применить**.

Конвертер требует `bash` и `awk` (mawk) — оба есть в образе. Все пути и ассеты
берутся из `/var/lib/zapret2`.

## Пресеты

Кнопка **▤ Пресеты** открывает список всех пресетов из
`/var/lib/zapret2/presets`:

- имя, число стратегий, статус ассетов (`ассеты OK` / `нет N файлов`),
  дата, признак активного;
- поиск по имени;
- **просмотр** — конвертация, список стратегий, порты, `dry-run OK`,
  `Lua init OK`, отчёт конвертера;
- **применить** — заменить стратегии и глобалы, слить порты, бэкап конфига,
  пометить пресет активным; с перезапуском или без;
- **редактировать** raw `.txt`, **копировать**, **удалить** (удалённый пресет
  переносится в `managed/trash`, а не стирается).

### Синхронизация с GitHub

В панели пресетов выберите источник в списке **GitHub** и нажмите
**⟳ С GitHub**:

- Zapret2 GUI (140 пресетов winws2);
- Magisk Zapret2 (98 + lua/bin/lists);
- Zapret2 Universal Interface (82 + lua/bin/lists);
- Zapret2 YouTube & Discord (70 + lua/bin/lists).

Приложение скачивает архив репозитория, берёт пресеты и ассеты, проверяет
каждый пресет через `nfqws2 --dry-run` и импортирует. Существующие пресеты
по умолчанию пропускаются; с галочкой «перезаписывать» обновляются только
изменённые — неизменённые пропускаются. Источники отдаёт
`GET /api/presets/sources`, запуск — `POST /api/presets/sync`. Для
синхронизации нужен доступ к GitHub с роутера.

### Импорт из ZIP

Кнопка **⬆ Импорт ZIP** открывает выбор архива. Перед выбором приложение
напоминает требуемую структуру. ZIP должен содержать корневые папки:

```
presets/   lua/   bin/   lists/
```

Пресеты — `presets/*.txt` (вложенные папки тоже поддерживаются); ассеты —
`lua/`, `bin/`, `lists/` относительно корня архива.

Импорт:

- находит `presets/*.txt`; если папки `presets/` нет, архив отклоняется;
- по ссылкам `@lua`, `@bin`, `--hostlist`, `--ipset` копирует нужные файлы
  в `/var/lib/zapret2/{lua,bin,lists}` с дедупом по SHA-256;
- при конфликте имён — в `.../_presets/<sha256>/` (общий каталог для
  одинаковых версий ассета, без пробелов в пути);
- пути в `.txt` переписываются на абсолютные `/var/lib/zapret2/...`;
- `--wf-raw-part` (windivert) не копируется: конвертер сопоставляет его по
  имени; inline-данные (`--hostlist-domains`, `--ipset-ip`) не трогаются;
- каждый пресет проверяется запуском `nfqws2 --dry-run`; пресеты с ошибкой
  не импортируются и попадают в отчёт;
- существующие пресеты по умолчанию пропускаются; галочка «перезаписывать»
  включает замену изменённых, неизменённые остаются как есть.

В отчёте показывается, сколько пресетов импортировано, пропущено, отклонено
и осталось без изменений, а также сколько ассетов использовано и записано.

## Списки hostlist/ipset

Кнопка **▦ Списки** открывает файлы из `/var/lib/zapret2/lists`:

- тип определяется по содержимому: домены / IP-CIDR / смешанный;
- строки, размер, дата; поиск по имени;
- редактирование raw: одна запись на строку, `#` и `;` — комментарии;
- **Проверить** — домены (включая `*.`), IPv4/IPv6 и CIDR; ошибки с номерами
  строк;
- **Сохранить** — файл + бэкап в `lists/.backups` (10 последних на файл);
- **Применить** — сохранить и перезапустить zapret2;
- ошибки валидации блокируют запись; галочка «сохранить несмотря на ошибки»
  нужна для уже существующих битых строк;
- **создать / копировать / удалить**; удаление переносит файл в `lists/.trash`.

Пример: в `cloudflare-ipset_v6.txt` есть строка 652 с лишним символом
(`2a02:26f0::/29\``) — редактор её покажет.

## Бэкапы и восстановление

Кнопка **⟲ Бэкапы**:

- **Конфиг** — `/opt/zapret2/config.bak.*`: создать бэкап, восстановить с
  проверкой `nfqws2 --dry-run` + Lua init, бэкапом текущего конфига и
  перезапуском zapret2;
- **Пресеты** — `managed/trash`: восстановить удалённый пресет;
- **Списки** — `lists/.backups` и `lists/.trash`: восстановить файл
  (текущая версия тоже уходит в бэкап);
- **Архивы** — `/var/backups/zapret2`:
  - создать `data-*.tar.gz` + копию конфига;
  - восстановить конфиг из `config-*`;
  - восстановить данные из `data-*.tar.gz`: перед заменой создаётся
    страховочный архив, сервис останавливается, после распаковки запускается;
    требуется ввести `RESTORE`. Восстанавливаются пресеты/ассеты/списки,
    **конфиг не меняется**.

Полные бэкапы установки, которые создаёт апдейтер, лежат там же:
`zapret2-<версия>-<дата>.tar.gz`.

## Обновление zapret2

Кнопка **Проверить обновления** в правом верхнем углу шапки обращается к GitHub
Releases (`bol-van/zapret2`) и сравнивает последний тег с `nfqws2 --version`.
Если доступна новая версия, появляется **Обновить до vX**; если установлена
последняя — **Переустановить vX** (полезно для починки файлов).

Перед запуском нужно ввести `UPDATE`. Дальше работает встроенный апдейтер:

1. скачивает `zapret2-<tag>.tar.gz` и `sha256sum.txt`, сверяет SHA-256 архива
   с digest из GitHub API и контрольные суммы всех бинарников из
   `sha256sum.txt`;
2. распаковывает релиз в `/var/lib/zapret2/update/...` (без симлинков,
   абсолютных путей и `..`);
3. проверяет, что новый `nfqws2 --version` запускается и сообщает нужный тег;
4. создаёт полный бэкап `/opt/zapret2` в
   `/var/backups/zapret2/zapret2-<версия>-<дата>.tar.gz`
   (хранятся 5 последних);
5. собирает новое дерево и сохраняет `config`, `config.bak.*`,
   `ipset/zapret-hosts-user*.txt`, `ipset/zapret-hosts-auto.txt` и
   `init.d/*/custom.d`;
6. останавливает zapret2, заменяет `/opt/zapret2`, обновляет существующие
   unit-файлы systemd и делает `daemon-reload`;
7. проверяет текущий конфиг новым бинарником: `nfqws2 --dry-run` + Lua init;
8. запускает сервис и проверяет, что он `active/running`.

Если шаг после остановки сервиса не удался, апдейтер автоматически возвращает
старое дерево и unit-файлы, запускает сервис и показывает ошибку. Сбойное
дерево остаётся рядом как `/opt/zapret2.failed.<дата>` для диагностики.

Данные в `/var/lib/zapret2` не затрагиваются, конфиг и пользовательские списки
переносятся в новую версию. `install_easy.sh` не используется. Для скачивания
релиза нужен доступ к GitHub.

Ручной откат из полного бэкапа:

```bash
sudo systemctl stop zapret2
sudo mv /opt/zapret2 /opt/zapret2.broken
sudo mkdir /opt/zapret2
sudo tar -xzf /var/backups/zapret2/zapret2-v1.0.7-YYYYMMDD-HHMMSS.tar.gz \
  -C /opt --strip-components=1
sudo systemctl start zapret2
```

## Тесты

```bash
pip install -r requirements-dev.txt
ruff check app tests
pytest -q
```

Тесты не требуют systemd и роутера: `CONTROL_MODE=mock`, все пути указывают во
временные каталоги. Покрыты: авторизация и смена пароля, заголовки безопасности,
отказ записи конфига без проверки синтаксиса, фоновое обновление с откатом,
разбор tar-архивов релиза, проверка контрольных сумм, подстановка путей в
пресетах и лимиты загрузок. Скрипты проверяются `bash -n`.
CI: `.github/workflows/ci.yml`.

На Windows несколько тестов (`bash -n`, POSIX-права) не проходят; для полного
прогона используйте Docker/WSL. На Windows `requirements-dev.txt` также тянет
`uvloop` — см. раздел «Разработка (без Docker)».

## Разработка (без Docker)

На Windows/десктопе удобно запускать в mock-режиме — команды не выполняются,
состояние хранится в памяти:

```powershell
cd zapret2-web
python -m venv .venv
.\.venv\Scripts\Activate.ps1
# uvloop в requirements.txt только для Linux; на Windows ставим базовые зависимости
pip install -r requirements.in
pip install pytest httpx ruff tree-sitter tree-sitter-javascript
$env:CONTROL_MODE="mock"
uvicorn app.main:app --reload --port 8080
```

На Linux `pip install -r requirements-dev.txt` ставит полный набор, включая
`uvloop`.

На Linux без контейнера можно поставить `CONTROL_MODE=systemctl` (нужен
доступ к systemd текущей машины и права root).

Импорт виндовых пресетов требует Linux-окружения с `bash` и `awk` (mawk/gawk).
На Windows локальный `bash` из WSL не подходит для путей вида `F:\...` —
конвертацию проверяйте в контейнере или на роутере.

## Безопасность

Контейнер намеренно привилегированный: он управляет systemd хоста и имеет
доступ к корню файловой системы (`/host`). Поэтому:

- **Пароль обязателен.** Приложение стартует, если задан `WEB_PASSWORD`,
  `WEB_PASSWORD_FILE` или сохранён `managed/auth.json`. Отключить авторизацию
  можно только явно: `WEB_AUTH_DISABLED=1`.
- Пароль лучше брать из файла (`WEB_PASSWORD_FILE`, см. комментарии в
  `docker-compose.yml`): значение из переменной окружения видно в `docker inspect`.
- Пароль можно сменить в UI (**Пароль**): 5–12 символов. Новый пароль
  сохраняется в `/var/lib/zapret2/managed/auth.json` (права `600`, открытый
  текст) и синхронизируется в `/host/opt/zapret2-web/.env`, если файл доступен.
  `auth.json` имеет приоритет над `.env`; для сброса удалите его и перезапустите
  контейнер.
- Basic Auth передаёт пароль в каждом запросе. Без TLS его можно перехватить в
  сети. Для доступа вне доверенного сегмента поставьте перед UI TLS-прокси
  (Caddy/nginx) и ограничьте порт firewall'ом.
- Доступ к API равен root-доступу к роутеру: конфиг (`PUT /api/config`) — это
  shell-скрипт, который init-скрипты zapret2 выполняют от root. `sh -n` проверяет
  только синтаксис.
- Ответы содержат `Content-Security-Policy`, `X-Frame-Options: DENY` и
  `X-Content-Type-Options: nosniff`. CSS и JS вынесены в отдельные файлы
  (`/static/style.css`, `/static/app.js`), поэтому CSP без `unsafe-inline`.
- Публикуйте порт только на LAN (`WEB_BIND`), не на `0.0.0.0`.
- Не выставляйте порт UI в интернет; для внешнего доступа — VPN/TLS-прокси.
- `privileged` + доступ к `/host` эквивалентны root на хосте: следите,
  кто имеет доступ к API.
- Базовый образ закреплён по digest, зависимости — в `requirements.txt`. Обновляйте
  их осознанно и после этого прогоняйте тесты.

## Особенности zapret2 на этом роутере

- Юнит: `/usr/lib/systemd/system/zapret2.service`, `Type=forking`.
- Запуск/остановка: `/opt/zapret2/init.d/sysv/zapret2 start|stop`.
- Конфиг: `/opt/zapret2/config` (root, `600`).
- Firewall: nftables, `table inet zapret2`.
- `systemctl restart` = stop + start, занимает ~1–2 секунды.
- Если порт 8080 на хосте занят другим сервисом, используйте `WEB_PORT=8090`
  (проверьте `ss -ltn`).
- Порт 8080 на хосте занят другим сервисом (слушает `*:8080` — стоит проверить,
  не торчит ли он в интернет), поэтому UI публикуется на `8090`.

## Roadmap

- [x] start / stop / restart + статус
- [x] Просмотр логов `journalctl -u zapret2`
- [x] Просмотр и редактирование конфига (`/host/...`)
- [x] Параметры конфига по группам
- [x] Редактор стратегий nfqws2 (создать/копировать/удалить/изменить)
- [x] Импорт виндовых пресетов с dry-run проверкой
- [x] Управление пресетами: список, импорт ZIP с ассетами, preview, apply, edit
- [x] Синхронизация пресетов с GitHub (с пропуском неизменённых)
- [x] Смена пароля через UI (5–12 символов)
- [x] Редактор списков hostlist/ipset
- [x] Бэкапы и восстановление (конфиг, пресеты, списки, данные)
- [x] Обновление zapret2 в один клик
- [x] Тесты и CI
- [ ] Несколько сервисов / профилей

## Диагностика

**`Unit zapret2.service could not be found`** — неверное имя юнита.
Проверьте `ZAPRET_SERVICE` (см. выше).

**`Failed to connect to bus`** — контейнер запущен без `privileged`/`pid: host`
или без `nsenter`. Проверьте `docker-compose.yml` и `CONTROL_MODE`.

**`permission denied` при `docker compose`** — запускайте через `sudo docker
compose` или добавьте пользователя в группу `docker` (это эквивалент root).

**`bind: address already in use`** — порт 8080 занят или `WEB_BIND` указывает
на адрес, которого нет на интерфейсе.

**Кнопки не работают, статус «неизвестно»** — посмотрите
`sudo docker compose logs -f` и `curl -u ... /api/status`; в поле `error` будет
текст ошибки от `systemctl`.

**После установки Docker пропал интернет/маршрутизация** — сравните
`nft list ruleset` с сохранённым слепком; Docker добавляет свои chains в
`ip filter`/`ip nat`. Откат: `sudo nft -f /root/nft-before-docker.ruleset`.
