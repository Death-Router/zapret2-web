# zapret-preset-import

Перенос стратегий из **Windows-запрета** (winws2 / Zapret2 GUI) в **zapret2 на Linux**.

Скрипт читает пресет `winws2_builtin\*.txt`, переписывает его в формат опций `nfqws2`
и умеет либо отдать готовый блок, либо вставить его в `config` с бэкапом.

Проверено на всех **140** встроенных пресетах `C:\Zapret\Dev\presets\winws2_builtin`
(0 ошибок разбора, 0 пустых стратегий), а также на реальном `R:\zapret2\config`.

---

## 1. Быстрый старт

```bash
# каталог установки, где лежат lua/, bin/, lists/ и presets/ (по умолчанию /share/zapret2)
tools/zapret-import-preset.sh -i /share/zapret2 Ростелеком /opt/zapret2/config

# только сгенерировать файлы (конфиг не передаётся — он не трогается)
tools/zapret-import-preset.sh -i /share/zapret2 "/mnt/c/Zapret/Dev/presets/winws2_builtin/Ростелеком.txt"

# то же + перезапуск zapret2 его собственным init-скриптом
sudo tools/zapret-import-preset.sh -i /share/zapret2 --restart Ростелеком /opt/zapret2/config

# сначала посмотреть план, ничего не записывая
tools/zapret-import-preset.sh -i /share/zapret2 --dry-run Ростелеком /opt/zapret2/config

# другой каталог установки вместо /share/zapret2
tools/zapret-import-preset.sh -i /opt/zapret2 Ростелеком /opt/zapret2/config
```

`-i` (или `--install=DIR`) — **один** параметр на все данные: `DIR/lua`, `DIR/bin`,
`DIR/lists`, `DIR/presets`. Если он не указан, берётся `/share/zapret2`
(`ROOT_DEFAULT` в блоке `PATHS AND COMMANDS`). Пресет можно задавать именем —
оно ищется в `DIR/presets` (`Ростелеком` → `DIR/presets/Ростелеком.txt`) — или полным путём.

Имя ищется **без учёта регистра**, потому что имена пресетов набирают руками или копируют
из проводника Windows, где регистр свой:

```bash
zapret-import-preset.sh -i /share/zapret Универсал      # найдёт presets/универсал.txt
zapret-import-preset.sh -i /share/zapret УНИВЕРСАЛ.txt  # тоже
```

Сначала берётся точное имя, потом то же имя с `.txt`, и только потом вариант в другом
регистре. Если в каталоге два файла, отличающихся лишь регистром (`Тест.txt` и `ТЕСТ.txt`),
скрипт не угадывает, а перечисляет их и просит полный путь. Регистр учитывается для
латиницы и для кириллицы (включая `Ё`), при этом сравнение идёт по байтам UTF-8, так что
локаль терминала на результат не влияет.

Перезапуск по умолчанию **выключен** (`--restart` включает его, `--no-restart` — снова
выключает). Запускается именно `/opt/zapret2/init.d/sysv/zapret2 restart`, не
`systemctl`. Если init вернул ошибку или после перезапуска нет процесса `nfqws2`,
скрипт об этом скажет и покажет команды диагностики и отката к бэкапу.

### Где ищется конфиг

Конфиг — **отдельный аргумент**, он не берётся из каталога `-i`:

1. второй позиционный аргумент;
2. иначе `CONFIG_DEFAULT` = `/opt/zapret2/config`, если файл существует;
3. иначе скрипт только генерирует файлы и ничего не устанавливает.

Если в каталоге `-i` лежит свой `config`, скрипт про него скажет, но сам не возьмёт:
в вашей установке скрипты (`/opt/zapret2/config`) и данные (`/share/zapret2`) лежат
в разных местах, и молча смешивать их нельзя.

## 1.1. Все пути — в начале скрипта

В `tools/zapret-import-preset.sh` есть блок `PATHS AND COMMANDS`; правьте его, а не
тело скрипта:

| переменная | по умолчанию | зачем |
|---|---|---|
| `ROOT_DEFAULT` | `/share/zapret2` | каталог установки: `lua/`, `bin/`, `lists/`, `presets/` (`-i DIR` перекрывает) |
| `HOSTROOT_DEFAULT` | `= ROOT` | тот же каталог при генерации файлов (`HOSTROOT`) |
| `LUA_DIR_DEFAULT` | *(пусто → `ROOT/lua`)* | каталог для `--lua-init=@…` |
| `BIN_DIR_DEFAULT` | *(пусто → `ROOT/bin`)* | каталог для `--blob=…:@…` |
| `LISTS_DIR_DEFAULT` | *(пусто → `ROOT/lists`)* | каталог для `--hostlist=`, `--ipset=` |
| `CONFIG_DEFAULT` | `/opt/zapret2/config` | конфиг, если не передан аргументом |
| `OUT_DEFAULT` | `$PWD/zapret-presets` | куда писать `.snapshot/.active/.report` |
| `WRITABLE_DEFAULT` | *(пусто)* | каталог для `state=`; пусто — `--writable` отбрасывается |
| `INIT_SCRIPT_DEFAULT` | `/opt/zapret2/init.d/sysv/zapret2` | чем перезапускать |
| `SUDO_DEFAULT` | `sudo` | чем повышать права; `SUDO=""` — без sudo |

Каждую можно переопределить переменной окружения с тем же именем без `_DEFAULT`:
`ROOT`, `HOSTROOT`, `LUA_DIR`, `BIN_DIR`, `LISTS_DIR`, `CONFIG_DEFAULT`, `OUT`,
`WRITABLE`, `INIT_SCRIPT`, `SUDO`.

### Как быстро поменять корень `/share/zapret2`

`/share/zapret2` — это не константа, а значение по умолчанию каталога установки. Пути
внутри `NFQWS2_OPT` собираются из него, поэтому меняются одним параметром:

```bash
tools/zapret-import-preset.sh -i /opt/zapret2 <пресет> /opt/zapret2/config
```

Меняется только каталог, структура остаётся той же (`<DIR>/lua`, `<DIR>/bin`,
`<DIR>/lists`, `<DIR>/presets`). Навсегда — поправить `ROOT_DEFAULT` в блоке
`PATHS AND COMMANDS`.

Что именно происходит с путём из пресета:

| путь в пресете | при `-i /opt/zapret2` |
|---|---|
| относительный `lists/x.txt` | `/opt/zapret2/lists/x.txt` |
| `/share/zapret2/lists/x.txt` (прежний каталог) | `/opt/zapret2/lists/x.txt` |
| `/opt/zapret2/lists/x.txt` (уже правильный) | без изменений |
| `/usr/share/...`, `/etc/...` и любой другой | **без изменений** |

То есть переписывается только то, что лежит **в каталоге своего типа** — `…/lua`,
`…/bin` или `…/lists`. Файл, специально положенный в другое место, скрипт не «увезёт».
Побочный плюс: блок можно прогнать повторно (в том числе уже сконвертированный) с другим
каталогом — прежний не останется, а правильный не сломается.

Если lua/bin/lists лежат не под одним каталогом, работают `LUA_DIR`/`BIN_DIR`/`LISTS_DIR`,
они важнее `-i` для своего типа:

```bash
LUA_DIR=/opt/zapret2/lua BIN_DIR=/share/zapret2/bin LISTS_DIR=/share/zapret2/lists \
  tools/zapret-import-preset.sh <пресет> /opt/zapret2/config
```

против `-i /share/zapret2` поменяет только `--lua-init`:

```
--lua-init=@/opt/zapret2/lua/zapret-antidpi.lua
--blob=tls_google:@/share/zapret2/bin/tls_clienthello_www_google_com.bin
--hostlist=/share/zapret2/lists/zapret-moe.txt
```

Ведущий компонент (`lua/`, `bin/`, `lists/`) при подстановке отбрасывается, двойных
сегментов (`lua/lua`, `bin/bin`, `@@`) не бывает.

Скрипт сразу печатает, какой каталог установки взят, а если нужных подкаталогов нет
на этой машине — предупреждает. Опечатка иначе всплывает только при старте nfqws2
(`file not found`), уже после перезапуска:

```
install     : /share/zapret2   (lua, bin, lists, presets)
              lua=<install>/lua bin=<install>/bin
              lists=<install>/lists
```

Проверить, что получится, ничего не записывая:

```bash
tools/zapret-import-preset.sh -i /share/zapret2 --dry-run Ростелеком /opt/zapret2/config
# или просто посмотреть готовый блок:
grep -o -- '--lua-init=@[^ ]*\|--blob=[^ ]*\|--hostlist=[^ ]*' <пресет>.active | head
```

После установки:

```bash
# если пути отличаются от /share/zapret2 и /opt/zapret2
OUT=/root/zapret-presets tools/zapret-import-preset.sh -i /share/zapret2 Ростелеком /opt/zapret2/config

systemctl restart zapret2
ps aux | grep nfqws2      # демон должен жить
```

Перезапуск можно поручить самому скрипту — он вызовет **собственный** sysv-скрипт zapret2
(`/opt/zapret2/init.d/sysv/zapret2 restart`), а не `systemctl`:

```bash
tools/zapret-import-preset.sh -i /share/zapret2 --restart Ростелеком /opt/zapret2/config
```

Без `--restart` (или с `--no-restart`) скрипт только печатает готовую команду.
Коды возврата перезапуска: `0` — всё поднялось, `1` — инициализатор не найден/упал,
`4` — инициализатор вернул успех, но процесса `nfqws2` нет. В любом неуспешном случае
печатается команда отката из `config.bak.<дата>`.

## 2. Что появляется на выходе

Для пресета `Ростелеком.txt` в каталоге `OUT` (по умолчанию `./zapret-presets`):

| файл | что внутри |
|---|---|
| `Ростелеком.snapshot` | полный перевод: все опции, включая все `--lua-init` и `--blob` |
| `Ростелеком.active` | то же без одной строки `--lua-init=…/zapret-lib.lua`, которую уже даёт инициализатор — это содержимое `NFQWS2_OPT` |
| `Ростелеком.report` | отчёт: порты для `NFQWS2_PORTS_*`, список нужных ipset/hostlist, предупреждения |

`active` содержит **только строки опций и пустые строки** — его можно вставлять между
кавычками `NFQWS2_OPT="` и `"` как есть. Комментарии никогда не попадают внутрь кавычек:
инициализатор раскрывает `$(NFQWS2_OPT)` **без кавычек**, и любой «мусорный» токен уронил
бы nfqws2 при старте.

## 3. Что именно переводится

### 3.0. Эталон, к которому приведён конвертер

Отправная точка — таблица `zapret.xlsx`, по которой собран **рабочий** `config`.
Её обработка (`process!A1`) делает ровно это:

```
=IFS(source="","",  ЛЕВСИМВ(source)="#","",  ЛЕВСИМВ(source,5)="--wf-","",  source=source)
```
плюс переписывание путей: `=@` → `=@/share/zapret2/`, `:@` → `:@/share/zapret2/`,
`=lists/` → `=/share/zapret2/lists/`.

Из этой формулы следуют все правила ниже, и конвертер воспроизводит их **побайтно**:
для `Ростелеком.txt` вывод совпадает с эталоном — 385 из 385 строк, порядок идентичен.

### 3.1. Прямой перенос (1-в-1)

`--filter-tcp`, `--filter-udp`, `--filter-l7`, `--hostlist*`, `--ipset*`,
`--out-range`, `--in-range`, `--payload`, `--lua-desync`, `--new`, `--name`,
`--blob`, `--lua-init`, `--ctrack-disable`, `--ipcache-*`.
Пути переписываются относительно `HOSTROOT` (по умолчанию `/share/zapret2`).

Порядок опций внутри стратегии **не меняется**: `--payload`/`--in-range`/`--out-range`
позиционные и действуют на все последующие `--lua-desync` до одноимённого фильтра.

### 3.1.1. Первый профиль — без `--new`

Как в эталоне: блок начинается с `--name=<первая стратегия>`, и только последующие
профили открываются `--new`. Лишний `--new` перед первым сдвинул бы нумерацию
профилей на 1, а на неё опираются lua-стратегии (`circular`/`strategy=`,
`white_sni` с `state=`).

### 3.2. Удаляется

| опция | почему |
|---|---|
| `--wf-tcp-*`, `--wf-udp-*`, `--wf-tcp-empty` | опции windivert, в `nfqws2` их **нет**; такая строка в `NFQWS2_OPT` убивает демон с `unrecognized option`. Именно это удаляет и формула эталона (`ЛЕВСИМВ(source,5)="--wf-"`) |
| `--wf-raw-filter`, `--wf-raw`, `--ssid-*`, `--nlm-*` | Windows-only, эквивалента нет (сообщается в отчёте) |
| строки `#` и пустые | как в эталоне |
| **первая** `--lua-init=@…/zapret-lib.lua` | её уже подставляет инициализатор из `/opt/zapret2/lua`. Две разные версии `zapret-lib` в одном состоянии ломают `custom_funcs.lua` и другие модули пресета |

`--name` **сохраняется** (как в эталоне): имена нужны в debug-логах, а лишние слова
от пробелов nfqws2 игнорирует. `--new` — обязателен: это единственное, что открывает
новый профиль; без него файл, использованный двумя стратегиями, даёт
`failed to register ipset`.

### 3.2.0. Опции со данными не превращаются в пути

`--hostlist-domains`, `--hostlist-exclude-domains`, `--ipset-ip` и
`--ipset-exclude-ip` несут **сами данные** (домены или подсети через запятую), а не имя
файла. К ним не добавляется префикс установки. Иначе получалось
`--hostlist-domains=/share/zapret2/7tv.app,7tv.io`, nfqws2 принимал это за файл,
не мог открыть и валил старт.

### 3.2.1. Что остаётся из `--lua-init` / `--blob`

В `active` вырезана только `zapret-lib.lua` — её инициализатор
(`common/linux_daemons.sh`, `NFQWS2_OPT_BASE`) и так передаёт первой, а две разные версии
библиотеки в одном состоянии ломают `custom_funcs.lua`. Всё остальное сохраняется:

* `zapret-antidpi.lua` и `zapret-auto.lua` — как в эталоне: повторная загрузка тех же
  файлов лишь переопределяет таблицы тем же кодом, и рабочий конфиг zapret2 делает так же;
* дополнительные модули пресета — `custom_funcs.lua`, `custom_diag.lua`,
  `zapret-multishake.lua`, `fakemultisplit.lua`, `fakemultidisorder.lua`;
* **все** `--blob=…`, включая `blob=game_active`, `blob=discord_active`, `tls_*`, `quic_*`.

В `snapshot` сохраняются **все** `--lua-init`, включая `zapret-lib.lua`: это полная картина
пресета. Отличие `snapshot` от `active` — ровно эта одна строка.

Причина: блобы в стратегиях задаются **по имени**, и отсутствующий блоб — это не «пропуск
приёма», а отказ nfqws2 стартовать (`blob not found`). Конвертер сам проверяет, что каждый
используемый блоб определён (`--blob=NAME:`), встроен в nfqws2 (`fake_default_tls/http/quic`)
или создаётся Lua-модулем пресета (`custom_funcs.lua` задаёт `fake_zero64`,
`fake_unknown_256`), и иначе отказывается выдавать блок.

### 3.2.2. `--writable`

Windows-значение (`user/winws2`) на Linux бессмысленно: nfqws2 раскрывает относительный
путь от текущего каталога и при неудаче `make_writable_dir()` **завершается**. Поэтому по
умолчанию опция отбрасывается (в отчёте видно, что и почему) — стратегии работают, но
не сохраняют своё «состояние» (`state=…`) между перезапусками.

Нужен персистентный state — укажите заведомо рабочий каталог, существующий и доступный на
запись пользователю демона:

```bash
tools/winws2-to-nfqws2.sh -w /var/lib/zapret2/lua <preset> active
# или
WRITABLE=/var/lib/zapret2/lua tools/zapret-import-preset.sh <preset> <config>
```

### 3.3. `--wf-raw-part` → приближение по типу трафика

Windivert-фильтры в Linux не работают, но смысл «я хочу только STUN» переносится
в `nfqws2` через `--out-range`/`--payload`. Привязка идёт к профилю, которому эта опция
подходит (по `--filter-tcp`/`--filter-udp`), и только если профиль сам не задаёт
`--payload`:

| фильтр | что подставляется |
|---|---|
| `discord_media` | порты `50000-50099,19294-19344` → отчёт; `--payload=discord_ip_discovery`, `--out-range=-n4` |
| `stun` / `stun_bidirectional` | порты `3478-3481` → отчёт; `--payload=stun`, `--out-range=-n8` (и `in-range` для bidi) |
| `quic_initial_ietf` | `--payload=quic_initial`, `--out-range=-n8` |
| `wireguard` | `--payload=wireguard_initiation,wireguard_cookie,wireguard_response` |
| `discord_bidirectional`, `games_udp_bidirectional` | диапазон портов → отчёт, `--out-range/in-range` |
| `*_AS…_remote` (подсети) | только порты `80,443` + предупреждение |

Нераспознанные фильтры не выдумываются: их список с пояснением уходит в отчёт.

### 3.4. Порты ядра — главное отличие от Windows

На Windows трафик отбирает windivert (по пейлоадам). На Linux отбирает nftables/iptables
по **порту** (`NFQWS2_PORTS_TCP`, `NFQWS2_PORTS_UDP`). Скрипт сам приводит эти строки
в конфиге к тому, что нужно пресету.

Три режима (`--ports=`):

| режим | что делает |
|---|---|
| `merge` (по умолчанию) | **объединяет** нужное с уже стоящим в конфиге — ничего не теряется |
| `replace` | ставит ровно то, что нужно пресету |
| `keep` | не трогает порты вовсе |

```bash
# объединить (безопасно): старые порты сохраняются, новые добавляются
sudo zapret-import-preset.sh -i /share/zapret2 Ростелеком /opt/zapret2/config

# ровно по пресету
sudo zapret-import-preset.sh -i /share/zapret2 --ports=replace Ростелеком /opt/zapret2/config

# только посмотреть, ничего не менять
sudo zapret-import-preset.sh -i /share/zapret2 --dry-run Ростелеком /opt/zapret2/config
```

Пример вывода:

```
Ports (mode: merge):
  NFQWS2_PORTS_TCP : 80,443          -> 80,443-65535
  NFQWS2_PORTS_UDP : 443             -> 443,3478-3481,5000-65535
```

Списки нормализуются: диапазоны склеиваются, дубликаты убираются (`80` + `443-65535`
→ `80,443-65535`). Строки `*_KEEPALIVE` никогда не изменяются. Повторный запуск
идемпотентен — если портов уже достаточно, скрипт пишет `already sufficient`.

Отдельная утилита для ручных экспериментов:

```bash
tools/portlist.sh merge "80,443" "443-65535"   # -> 80,443-65535
tools/portlist.sh contains "80,443-65535" "443-2000" && echo покрыто
```

## 4. Ручная установка (без записи в конфиг)

```bash
tools/winws2-to-nfqws2.sh preset_lf.txt active > block.txt 2> report.txt
```
Содержимое `block.txt` — между `NFQWS2_OPT="` и `"`. Исходник перед вызовом должен быть
в LF: `lib/convert-crlf.sh preset.txt preset_lf.txt`.

## 5. Состав

```
tools/zapret-import-preset.sh   единая точка входа: конвертация, порты, установка в config
tools/winws2-to-nfqws2.sh       конвертер одного пресета, режимы snapshot|active
tools/portlist.sh               объединение/нормализация списков портов
lib/winws2-scan.awk             разбор пресета: токены, кавычки, деление на стратегии
lib/winws2-to-nfqws2.awk        сборка опций nfqws2, отчёт по портам/спискам
lib/wf-raw-part.awk             таблица «windivert-фильтр → тип трафика»
lib/portlist.awk                арифметика диапазонов портов
lib/convert-crlf.sh             CRLF → LF (исходник не меняется)
```

## 6. Зависимости и ограничения

Нужны только `bash`, `awk` (gawk или mawk), `grep`, `sed`, `mktemp`, `tr`.
Python/`nfqws2` не требуются — скрипт сам ничего не запускает; демон перезапускается
только по `--restart`, через собственный sysv-скрипт zapret2.

- `nfqws2` на Linux сам создаёт блобы `fake_default_tls`, `fake_default_http`,
  `fake_default_quic`; все остальные блобы берутся из `--blob=` пресета и обязательны.
- Inline-Lua (`--lua-init=…` без `@`) сохраняется как есть; если в нём есть `$(` или
  обратные кавычки, конвертер откажется (внутри `NFQWS2_OPT` это выполнилось бы как
  подстановка команды).
- `--template`/`--import` раскрывает сам `winws2`; здесь они не разворачиваются.
- Инициализатор всегда добавляет `--lua-init` для `zapret-lib`, `zapret-antidpi`,
  `zapret-auto`; в `active` снята только строка `zapret-lib`, остальные модули пресета
  остаются (в эталонном конфиге они тоже есть).

## 7. Регрессия

Проверки, которые прошли на всём наборе 140 пресетов:

- stdout содержит только `--…` и пустые строки;
- нет `--wf-*`/`--writable`/`--ssid*`/`--nlm*`, `--name` есть (кроме `--new=NAME`), и
  **есть `--new`** на каждой границе стратегии (число `--new` = число стратегий − 1);
- ни в одном профиле нет двух ссылок на один и тот же ipset/hostlist;
- опции с данными (`hostlist-domains`, `*-ip`) не превращаются в пути;
- `snapshot` отличается от `active` ровно одной строкой (`zapret-lib.lua`);
- пути в блоке собираются из `-i`/`LUA_DIR`/`BIN_DIR`/`LISTS_DIR`, без
  `lua/lua`, `bin/bin`, `lists/lists` и `@@`; `-i <новый>` переписывает ровно каталог
  и ничего больше (140/140 пресетов), чужие абсолютные пути остаются как есть;
- без `-i` результат байт-в-байт равен эталону `zapret.xlsx`;
- пресет можно задать именем (`Ростелеком`) — он находится в `<install>/presets`,
  в том числе с пробелами в имени;
- каждый используемый блоб определён, встроен или создаётся Lua-модулем;
- ни одно значение опции не содержит пробела;
- в каждом отчёте обе строки `NFQWS2_PORTS_*`;
- при установке в `config`: всё вне блока `NFQWS2_OPT` байт-в-байт как было
  (`*_KEEPALIVE` не трогаются), `bash -n config` проходит, создаётся `config.bak.<дата>`,
  повторный запуск даёт тот же файл.

Проверено и на реальном кейсе `general 1.10.3 (game filter).txt` (тот, что давал
`unrecognized option: wf-tcp-out=…` и `failed to register ipset`): 102 профиля
(`--new` = 102), ни одного `--wf-*`, `game_active` определён до использования,
`fake_zero64` приходит из `custom_funcs.lua`.