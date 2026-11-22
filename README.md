# zapret2-web

Веб-интерфейс управления сервисом **zapret2** на роутере с Ubuntu.
Умеет: статус, **start / stop / restart**, просмотр **логов**,
редактирование **конфига**, управление **стратегиями nfqws2**,
импорт виндовых пресетов и проверку **обновлений**.
Приложение работает в Docker-контейнере на том же роутере.

## Требования

- Ubuntu 22.04+ (проверено на 26.04 `resolute`, kernel 7.x);
- Docker Engine + compose plugin;
- установленный systemd-сервис `zapret2`;
- root-доступ (управление сервисом и привилегированный контейнер).

## Как это устроено

```
┌─────────────────────── Docker ───────────────────────┐
│  zapret2-web (FastAPI + HTML)                        │
│    privileged + pid: host                            │
│         │                                            │
│         │ nsenter -t 1 -m -u -i -n -p -- systemctl   │
└─────────┼────────────────────────────────────────────┘
          ▼
   systemd хоста (PID 1)  ──►  zapret2.service
```

- `privileged: true` и `pid: host` дают контейнеру доступ к PID 1 хоста.
- `nsenter` входит в пространства имён хоста и вызывает хостовый `systemctl`.
- Корень хоста смонтирован в `/host` — задел для будущего редактирования
  стратегий, конфигов и обновления zapret2.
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
  managed/trash/         # удалённые пресеты
```

Полные архивы данных и копии конфига лежат в `/var/backups/zapret2`.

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
nano .env            # задать WEB_PASSWORD, проверить WEB_BIND и ZAPRET_SERVICE

sudo docker compose up -d --build
```

Открыть: `http://<LAN-IP>:<WEB_PORT>` (логин/пароль из `.env`).
На текущем роутере: `http://192.168.10.1:8090`.

Проверка:

```bash
sudo docker compose ps
sudo docker compose logs -f
curl -u admin:пароль http://192.168.10.1:8090/api/status
```

### Медленный Docker Hub

В некоторых регионах Docker Hub отдаёт слои очень медленно (десятки КБ/с),
и сборка на роутере может занять десятки минут. Обход — собрать образ на
быстрой машине и перенести по LAN:

```powershell
# на Windows (кэш Docker Desktop обычно уже содержит базовый образ)
docker build -t zapret2-web:latest .
docker save -o zapret2-web.tar zapret2-web:latest
scp zapret2-web.tar oleg@192.168.10.1:/tmp/
```

```bash
# на роутере
sudo docker load -i /tmp/zapret2-web.tar
rm /tmp/zapret2-web.tar
cd /opt/zapret2-web && sudo docker compose up -d --no-build
```

Готовый скрипт: `scripts/deploy-image.ps1`.

## Переменные окружения

| Переменная         | По умолчанию    | Описание                                                        |
|--------------------|-----------------|-----------------------------------------------------------------|
| `ZAPRET_SERVICE`   | `zapret2`       | Имя systemd-юнита (`zapret2`, `zapret`, `zapret2.service`, …)    |
| `CONTROL_MODE`     | `nsenter`       | `auto` / `nsenter` / `systemctl` / `mock`                        |
| `CONTROL_TIMEOUT`  | `20`            | Таймаут одной команды `systemctl`, секунды                      |
| `WEB_BIND`         | `192.168.10.1`  | Адрес публикации порта (только LAN)                             |
| `WEB_PORT`         | `8080`          | Порт на хосте (на этом роутере 8080 занят qBittorrent → `8090`) |
| `WEB_USER`         | `admin`         | Логин HTTP Basic Auth                                           |
| `WEB_PASSWORD`     | —               | Пароль. Пустой = авторизация отключена (не рекомендуется)       |
| `ZAPRET_CONFIG_PATH` | `/host/opt/zapret2/config` | Активный конфиг внутри контейнера                  |
| `ZAPRET_BIN`       | `/opt/zapret2/nfq2/nfqws2` | Бинарник для определения версии (путь на хосте)    |
| `ZAPRET_UPDATE_CMD`| —               | Команда обновления (на хосте). Пусто = выключено                |
| `ZAPRET_UPDATE_TIMEOUT` | `600`      | Таймаут команды обновления, секунды                             |
| `ZAPRET_DATA_ROOT` | `/var/lib/zapret2` | Каталог данных (lua/bin/lists/presets) для конвертера пресетов       |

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
| GET   | `/api/logs?lines=300`    | Последние строки журнала сервиса  |
| GET   | `/api/config`            | Прочитать активный конфиг         |
| PUT   | `/api/config`            | Сохранить конфиг (бэкап + `sh -n`)|
| GET   | `/api/config/schema`     | Параметры по группам для UI       |
| PUT   | `/api/config/values`     | Изменить выбранные параметры      |
| GET   | `/api/strategies`        | Список стратегий nfqws2           |
| PUT   | `/api/strategies`        | Сохранить стратегии (+ порты)     |
| POST  | `/api/strategies/validate` | Проверить стратегии через dry-run |
| GET   | `/api/presets`           | Список пресетов                   |
| GET   | `/api/presets/{name}`    | Пресет, ассеты, missing           |
| PUT   | `/api/presets/{name}`    | Сохранить .txt                    |
| DELETE| `/api/presets/{name}`    | Удалить пресет                    |
| POST  | `/api/presets/copy`      | Копировать пресет                 |
| POST  | `/api/presets/import`    | Импорт ZIP (пресеты + ассеты)     |
| POST  | `/api/presets/import-folder` | Импорт папки (multipart)      |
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
| GET   | `/api/version`           | Версия zapret2                    |
| GET   | `/api/update/check`      | Проверить обновления на GitHub    |
| POST  | `/api/update`            | Выполнить `ZAPRET_UPDATE_CMD`     |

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

## Логи

Вкладка «Логи» показывает `journalctl -u zapret2` (по умолчанию 300 строк,
до 2000) с автообновлением раз в 5 секунд.

## Редактирование конфига

Вкладка «Конфиг» открывает **графический редактор**: 50 параметров
сгруппированы по вкладкам (Основное, Сеть, nfqws2, Стратегии, Списки и ipset,
Маркировка и хуки). Для каждого параметра есть тип (переключатель, число,
список, порты, hex, текст), подсказка и оригинальное описание из
`config.default` репозитория zapret2.

- Комментарии, порядок и форматирование конфига сохраняются: меняются только
  значения выбранных параметров.
- Закомментированные параметры можно включить галочкой «включён», активные
  необязательные — выключить.
- Перед записью создаётся `config.bak.YYYYMMDD-HHMMSS` (хранится 10 последних).
- Содержимое проверяется через `sh -n`; при синтаксической ошибке запись
  отклоняется (`400`).
- Запись атомарная (temp + `rename`), права `600`.
- «Применить» сохраняет конфиг и перезапускает сервис; «Сохранить» — только файл.
- Raw-редактор остался под спойлером «Raw-редактор (для продвинутых)».

## Стратегии nfqws2

Кнопка **☰ Стратегии** на вкладке «Конфиг» открывает отдельную модалку:

- список всех блоков `--new` из `NFQWS2_OPT` с именем, фильтрами, hostlist/ipset
  и числом desync;
- поиск по имени, портам и содержимому;
- **создать / копировать / удалить / изменить**, менять порядок стрелками;
- имя хранится отдельно от опций, строка `--name=` добавляется автоматически;
- редактирование — raw-опции (одна на строку) + кнопка **Проверить**;
- **Применить** сохраняет и перезапускает zapret2, **Сохранить** — только файл.

### Проверка до записи

Перед сохранением бэкенд собирает временный файл опций и запускает на хосте:

```bash
nfqws2 --dry-run @/tmp/zapret2-check-*.opts
```

`--name` из проверки убираются (файловый парсер nfqws2 режет по пробелам),
добавляется `--lua-init=.../zapret-lib.lua`. Проверяются опции и доступность
blob/lists; синтаксис Lua не проверяется. При ошибке запись отклоняется (`400`),
конфиг не меняется.

### Импорт виндового пресета

- кнопка **⬆ Импорт пресета** (или drag&drop `.txt` на неё);
- пресет конвертируется встроенным `tools/zapret-preset-import`
  (проект `Death-Router/ppe-tracker`, вендорен с attribution);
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

### Импорт из папки Zapret GUI

Кнопка **⬆ Импорт папки** открывает выбор каталога. Выберите корень установки
Zapret GUI (`C:\Zapret\Dev` или `C:\Zapret`), где лежат `presets/`, `lua/`,
`bin/`, `lists/`. Клиент сам отфильтрует только эти каталоги и отправит
относительные пути. ZIP остаётся запасным вариантом (кнопка **ZIP**).

Структура:

```
presets/
  Мой пресет.txt
lua/
bin/
lists/
```

Импорт:

- проверяет пути (без `..`, абсолютных путей и симлинков);
- находит `presets/*.txt` (вложенные папки тоже);
- разбирает ссылки `@lua`, `@bin`, `--hostlist`, `--ipset`;
- копирует нужные файлы в `/var/lib/zapret2/{lua,bin,lists}` с дедупом по
  SHA-256; одинаковые файлы повторно не перезаписываются;
- при конфликте имён — в `.../_presets/<имя-пресета>/`;
- переписывает пути в `.txt` на абсолютные `/var/lib/zapret2/...`;
- `--wf-raw-part` (windivert) не копируется: конвертер сопоставляет его по
  имени; inline-данные (`--hostlist-domains`, `--ipset-ip`) не трогаются;
- существующие пресеты по умолчанию пропускаются; галочка «перезаписывать»
  включает замену.

Импорт 140 пресетов с ассетами занимает около 2–3 секунд. В отчёте
показывается, сколько ассетов использовано и сколько реально записано.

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

## Обновление

zapret2 установлен из релиза (не git), а `install_easy.sh` интерактивный,
поэтому автообновление включается явно:

```bash
# в /opt/zapret2-web/.env
ZAPRET_UPDATE_CMD=/opt/zapret2-web/update.sh
```

Команда выполняется на **хосте** через `nsenter` (в контейнере пути хоста
недоступны). Перед запуском создаётся бэкап конфига. Пример `update.sh`:

```sh
#!/bin/sh
set -e
cd /opt/zapret2
# скачать и распаковать новый релиз, затем запустить установку
# ./install_easy.sh
systemctl restart zapret2
```

Кнопка «Проверить обновления» обращается к GitHub Releases
(`bol-van/zapret2`) и сравнивает теги с текущей версией из `nfqws2 --version`.

## Разработка (без Docker)

На Windows/десктопе удобно запускать в mock-режиме — команды не выполняются,
состояние хранится в памяти:

```powershell
cd zapret2-web
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:CONTROL_MODE="mock"
uvicorn app.main:app --reload --port 8080
```

На Linux без контейнера можно поставить `CONTROL_MODE=systemctl` (нужен
доступ к systemd текущей машины и права root).

Импорт виндовых пресетов требует Linux-окружения с `bash` и `awk` (mawk/gawk).
На Windows локальный `bash` из WSL не подходит для путей вида `F:\...` —
конвертацию проверяйте в контейнере или на роутере.

## Безопасность

Контейнер намеренно привилегированный: он управляет systemd хоста и имеет
доступ к корню файловой системы (`/host`). Поэтому:

- **Всегда задавайте `WEB_PASSWORD`.**
- Публикуйте порт только на LAN (`WEB_BIND`), не на `0.0.0.0`.
- Не выставляйте порт UI в интернет; для внешнего доступа — VPN/TLS-прокси.
- `privileged` + доступ к `/host` эквивалентны root на хосте: следите,
  кто имеет доступ к API.
- Регулярно обновляйте базовый образ (`python:3.12-slim`).

## Особенности zapret2 на этом роутере

- Юнит: `/usr/lib/systemd/system/zapret2.service`, `Type=forking`.
- Запуск/остановка: `/opt/zapret2/init.d/sysv/zapret2 start|stop`.
- Конфиг: `/opt/zapret2/config` (root, `600`).
- Firewall: nftables, `table inet zapret2`.
- `systemctl restart` = stop + start, занимает ~1–2 секунды.
- Порт 8080 на хосте занят qBittorrent (слушает `*:8080` — стоит проверить,
  не торчит ли он в интернет), поэтому UI публикуется на `8090`.

## Roadmap

- [x] start / stop / restart + статус
- [x] Просмотр логов `journalctl -u zapret2`
- [x] Просмотр и редактирование конфига (`/host/...`)
- [x] Графический редактор параметров по группам
- [x] Редактор стратегий nfqws2 (создать/копировать/удалить/изменить)
- [x] Импорт виндовых пресетов с dry-run проверкой
- [x] Управление пресетами: список, ZIP с ассетами, preview, apply, edit
- [x] Редактор списков hostlist/ipset
- [x] Бэкапы и восстановление (конфиг, пресеты, списки, данные)
- [ ] Обновление zapret2 в один клик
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
