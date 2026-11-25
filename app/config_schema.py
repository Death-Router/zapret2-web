"""Типизированная схема параметров zapret2: группы, типы, подсказки."""

from __future__ import annotations

import re

from app.config_model import ParamEntry

GROUPS = [
    {"id": "general", "title": "Основное"},
    {"id": "network", "title": "Сеть"},
    {"id": "nfqws2", "title": "nfqws2"},
    {"id": "strategy", "title": "Стратегии"},
    {"id": "lists", "title": "Списки и ipset"},
    {"id": "marks", "title": "Маркировка и хуки"},
    {"id": "other", "title": "Прочее"},
]

GETLIST_OPTIONS = [
    "",
    "get_antizapret_domains.sh",
    "get_antifilter_allyouneed.sh",
    "get_antifilter_ip.sh",
    "get_antifilter_ipresolve.sh",
    "get_antifilter_ipsmart.sh",
    "get_antifilter_ipsum.sh",
    "get_refilter_domains.sh",
    "get_refilter_ipsum.sh",
    "get_reestr_preresolved.sh",
    "get_reestr_preresolved_smart.sh",
    "get_reestr_resolvable_domains.sh",
    "get_user.sh",
    "get_exclude.sh",
    "get_ipban.sh",
]

PARAMS: dict[str, dict] = {
    # --- Основное -------------------------------------------------------
    "FWTYPE": {
        "group": "general",
        "label": "Тип firewall",
        "type": "enum",
        "options": ["iptables", "nftables", "ipfw"],
        "required": True,
        "hint": "Движок правил. На этом роутере используется nftables.",
    },
    "POSTNAT": {
        "group": "general",
        "label": "Pre-NAT режим",
        "type": "bool",
        "hint": "1 — pre-NAT: видны IP клиентов, но меньше техник обхода. "
        "0 или выключено — post-NAT (по умолчанию).",
    },
    "INIT_APPLY_FW": {
        "group": "general",
        "label": "Применять firewall при start/stop",
        "type": "bool",
        "hint": "Init-скрипт применяет и снимает правила вместе с сервисом.",
    },
    "FLOWOFFLOAD": {
        "group": "general",
        "label": "Flow offload",
        "type": "enum",
        "options": ["donttouch", "none", "software", "hardware"],
        "hint": "Ускорение потоков. donttouch — не вмешиваться.",
    },
    "DISABLE_IPV4": {
        "group": "general",
        "label": "Отключить IPv4",
        "type": "bool",
        "hint": "Не обрабатывать IPv4-трафик.",
    },
    "DISABLE_IPV6": {
        "group": "general",
        "label": "Отключить IPv6",
        "type": "bool",
        "hint": "Не обрабатывать IPv6-трафик.",
    },
    "FILTER_TTL_EXPIRED_ICMP": {
        "group": "general",
        "label": "Фильтровать ICMP time exceeded",
        "type": "bool",
        "hint": "Отбрасывать ICMP time exceeded для соединений, изменённых nfqws.",
    },
    "TMPDIR": {
        "group": "general",
        "label": "Каталог временных файлов",
        "type": "string",
        "hint": "Если /tmp мал, можно указать другой каталог.",
    },
    "WS_USER": {
        "group": "general",
        "label": "Пользователь демонов",
        "type": "string",
        "hint": "Пользователь для демонов zapret (актуально для Keenetic).",
    },
    # --- Сеть -----------------------------------------------------------
    "IFACE_LAN": {
        "group": "network",
        "label": "LAN-интерфейс",
        "type": "string",
        "hint": "Можно несколько через пробел: eth0 eth1.",
    },
    "IFACE_WAN": {
        "group": "network",
        "label": "WAN-интерфейс",
        "type": "string",
        "hint": "Внешний интерфейс. Можно несколько через пробел.",
    },
    "IFACE_WAN6": {
        "group": "network",
        "label": "WAN-интерфейс IPv6",
        "type": "string",
        "hint": "Если не задан — используется IFACE_WAN.",
    },
    "OPENWRT_LAN": {
        "group": "network",
        "label": "OpenWrt: LAN-сети",
        "type": "string",
        "hint": "Список сетей, например: \"lan lan2\".",
    },
    "OPENWRT_WAN4": {
        "group": "network",
        "label": "OpenWrt: WAN IPv4",
        "type": "string",
        "hint": "Список WAN-интерфейсов IPv4.",
    },
    "OPENWRT_WAN6": {
        "group": "network",
        "label": "OpenWrt: WAN IPv6",
        "type": "string",
        "hint": "Список WAN-интерфейсов IPv6.",
    },
    "GETLIST": {
        "group": "network",
        "label": "Скрипт загрузки списков",
        "type": "enum",
        "options": GETLIST_OPTIONS,
        "hint": "Скрипт из /opt/zapret2/ipset. Пусто — списки не загружаются.",
    },
    "LISTS_RELOAD": {
        "group": "network",
        "label": "Команда перезагрузки списков",
        "type": "string",
        "hint": "Пусто — авто-выбор; \"-\" — отключить перезагрузку.",
    },
    # --- nfqws2 ---------------------------------------------------------
    "NFQWS2_ENABLE": {
        "group": "nfqws2",
        "label": "Включить nfqws2",
        "type": "bool",
        "required": True,
        "hint": "Основной обработчик трафика zapret2.",
    },
    "NFQWS2_PORTS_TCP": {
        "group": "nfqws2",
        "label": "TCP-порты",
        "type": "ports",
        "hint": "Порты и диапазоны через запятую: 80,443,8000-8100.",
    },
    "NFQWS2_PORTS_UDP": {
        "group": "nfqws2",
        "label": "UDP-порты",
        "type": "ports",
        "hint": "Порты и диапазоны через запятую.",
    },
    "NFQWS2_PORTS_TCP_KEEPALIVE": {
        "group": "nfqws2",
        "label": "TCP keepalive-порты",
        "type": "ports",
        "hint": "Перехват без connbytes-лимитера. Может сильно грузить CPU.",
    },
    "NFQWS2_PORTS_UDP_KEEPALIVE": {
        "group": "nfqws2",
        "label": "UDP keepalive-порты",
        "type": "ports",
        "hint": "Перехват без connbytes-лимитера. Пусто — выключено.",
    },
    "NFQWS2_TCP_PKT_OUT": {
        "group": "nfqws2",
        "label": "TCP пакетов исходящих",
        "type": "raw",
        "hint": "Число или shell-выражение, например $((6+$AUTOHOSTLIST_RETRANS_THRESHOLD)).",
    },
    "NFQWS2_TCP_PKT_IN": {
        "group": "nfqws2",
        "label": "TCP пакетов входящих",
        "type": "int",
        "min": 0,
        "max": 100000,
        "hint": "Сколько первых пакетов ответа перехватывать (connbytes).",
    },
    "NFQWS2_UDP_PKT_OUT": {
        "group": "nfqws2",
        "label": "UDP пакетов исходящих",
        "type": "raw",
        "hint": "Число или shell-выражение.",
    },
    "NFQWS2_UDP_PKT_IN": {
        "group": "nfqws2",
        "label": "UDP пакетов входящих",
        "type": "int",
        "min": 0,
        "max": 100000,
        "hint": "Сколько первых пакетов ответа перехватывать.",
    },
    "MODE_FILTER": {
        "group": "nfqws2",
        "label": "Режим фильтрации",
        "type": "enum",
        "options": ["none", "ipset", "hostlist", "autohostlist"],
        "required": True,
        "hint": "Как выбирать трафик для обработки.",
    },
    # --- Стратегии ------------------------------------------------------
    "NFQWS2_OPT": {
        "group": "strategy",
        "label": "Список стратегий nfqws2",
        "type": "textarea",
        "required": True,
        "hint": "Блоки разделяются --new. Меняйте осторожно: это ядро обхода DPI.",
    },
    # --- Списки и ipset -------------------------------------------------
    "SET_MAXELEM": {
        "group": "lists",
        "label": "Максимум элементов в наборах",
        "type": "int",
        "min": 1,
        "max": 10000000,
        "hint": "Используется для nft/ipset-наборов.",
    },
    "IPSET_OPT": {
        "group": "lists",
        "label": "Параметры наборов",
        "type": "raw",
        "hint": "Аргументы создания наборов, например: hashsize 262144 maxelem $SET_MAXELEM.",
    },
    "IPSET_HOOK": {
        "group": "lists",
        "label": "Хук дополнительных IP",
        "type": "string",
        "hint": "Скрипт, динамически добавляющий IP в наборы.",
    },
    "IP2NET_OPT4": {
        "group": "lists",
        "label": "Параметры ip2net IPv4",
        "type": "string",
        "hint": "Агрегация IPv4-префиксов.",
    },
    "IP2NET_OPT6": {
        "group": "lists",
        "label": "Параметры ip2net IPv6",
        "type": "string",
        "hint": "Агрегация IPv6-префиксов.",
    },
    "MDIG_THREADS": {
        "group": "lists",
        "label": "Потоков резолва",
        "type": "int",
        "min": 1,
        "max": 256,
        "hint": "Параллельные потоки для доменных списков.",
    },
    "GZIP_LISTS": {
        "group": "lists",
        "label": "Сжимать списки",
        "type": "bool",
        "hint": "gzip для больших списков.",
    },
    "AUTOHOSTLIST_INCOMING_MAXSEQ": {
        "group": "lists",
        "label": "Автохостлист: входящий maxseq",
        "type": "int",
        "min": 1,
        "max": 1000000,
        "hint": "Порог для входящих пакетов.",
    },
    "AUTOHOSTLIST_RETRANS_MAXSEQ": {
        "group": "lists",
        "label": "Автохостлист: retrans maxseq",
        "type": "int",
        "min": 1,
        "max": 1000000,
        "hint": "Порог ретрансмиссий.",
    },
    "AUTOHOSTLIST_RETRANS_THRESHOLD": {
        "group": "lists",
        "label": "Автохостлист: порог ретрансмиссий",
        "type": "int",
        "min": 1,
        "max": 100,
        "hint": "Сколько ретрансмиссий считать признаком DPI.",
    },
    "AUTOHOSTLIST_FAIL_THRESHOLD": {
        "group": "lists",
        "label": "Автохостлист: порог сбоев",
        "type": "int",
        "min": 1,
        "max": 100,
        "hint": "Сколько неудач считать признаком блокировки.",
    },
    "AUTOHOSTLIST_FAIL_TIME": {
        "group": "lists",
        "label": "Автохостлист: окно, сек",
        "type": "int",
        "min": 1,
        "max": 86400,
        "hint": "Временное окно анализа.",
    },
    "AUTOHOSTLIST_UDP_IN": {
        "group": "lists",
        "label": "Автохостлист: UDP входящих",
        "type": "int",
        "min": 0,
        "max": 1000,
        "hint": "Сколько UDP-пакетов ответа учитывать.",
    },
    "AUTOHOSTLIST_UDP_OUT": {
        "group": "lists",
        "label": "Автохостлист: UDP исходящих",
        "type": "int",
        "min": 0,
        "max": 1000,
        "hint": "Сколько UDP-пакетов запроса учитывать.",
    },
    "AUTOHOSTLIST_DEBUGLOG": {
        "group": "lists",
        "label": "Автохостлист: debug-лог",
        "type": "bool",
        "hint": "Писать срабатывания в ipset/zapret-hosts-auto-debug.log.",
    },
    # --- Маркировка и хуки ---------------------------------------------
    "DESYNC_MARK": {
        "group": "marks",
        "label": "Mark nfqws",
        "type": "hex",
        "hint": "Mark-бит для защиты от петель.",
    },
    "DESYNC_MARK_POSTNAT": {
        "group": "marks",
        "label": "Mark post-NAT",
        "type": "hex",
        "hint": "Mark-бит для post-NAT режима.",
    },
    "FILTER_MARK": {
        "group": "marks",
        "label": "Фильтр по mark",
        "type": "hex",
        "hint": "Обрабатывать только трафик с этим mark.",
    },
    "INIT_FW_PRE_UP_HOOK": {
        "group": "marks",
        "label": "Хук: до применения правил",
        "type": "string",
        "hint": "Скрипт, вызываемый перед поднятием firewall.",
    },
    "INIT_FW_POST_UP_HOOK": {
        "group": "marks",
        "label": "Хук: после применения правил",
        "type": "string",
        "hint": "Скрипт, вызываемый после поднятия firewall.",
    },
    "INIT_FW_PRE_DOWN_HOOK": {
        "group": "marks",
        "label": "Хук: до снятия правил",
        "type": "string",
        "hint": "Скрипт, вызываемый перед снятием правил.",
    },
    "INIT_FW_POST_DOWN_HOOK": {
        "group": "marks",
        "label": "Хук: после снятия правил",
        "type": "string",
        "hint": "Скрипт, вызываемый после снятия правил.",
    },
}


class SchemaError(ValueError):
    """Некорректное значение параметра."""


def _infer_type(value: str) -> str:
    if value in ("0", "1"):
        return "bool"
    if value.startswith("0x") and re.fullmatch(r"0x[0-9a-fA-F]+", value):
        return "hex"
    if re.fullmatch(r"-?\d+", value):
        return "int"
    return "string"


def param_meta(name: str, entry: ParamEntry) -> dict:
    meta = dict(PARAMS.get(name, {}))
    if not meta:
        meta = {
            "group": "other",
            "label": name,
            "type": _infer_type(entry.value),
            "hint": "",
            "can_disable": True,
        }
    meta.setdefault("group", "other")
    meta.setdefault("label", name)
    meta.setdefault("type", _infer_type(entry.value))
    meta.setdefault("hint", "")
    meta.setdefault("can_disable", not meta.get("required", False))
    if meta.get("required"):
        meta["can_disable"] = False
    return meta


def validate_value(name: str, value: str, meta: dict) -> str:
    kind = meta.get("type", "string")

    if kind == "bool":
        if value not in ("0", "1"):
            raise SchemaError(f"{name}: ожидается 0 или 1")
    elif kind == "int":
        try:
            number = int(value)
        except ValueError as exc:
            raise SchemaError(f"{name}: ожидается целое число") from exc
        minimum = meta.get("min")
        maximum = meta.get("max")
        if minimum is not None and number < minimum:
            raise SchemaError(f"{name}: минимум {minimum}")
        if maximum is not None and number > maximum:
            raise SchemaError(f"{name}: максимум {maximum}")
    elif kind == "hex":
        if not re.fullmatch(r"0x[0-9a-fA-F]+", value):
            raise SchemaError(f"{name}: ожидается hex вида 0x40000000")
    elif kind == "ports":
        if value:
            for token in value.split(","):
                if not token:
                    raise SchemaError(
                        f"{name}: ожидается список портов, например 80,443,8000-8100"
                    )
                if "-" in token:
                    parts = token.split("-")
                    if len(parts) != 2 or not all(
                        p.isascii() and p.isdigit() for p in parts
                    ):
                        raise SchemaError(
                            f"{name}: некорректный диапазон портов {token!r}"
                        )
                    start, end = int(parts[0]), int(parts[1])
                    if start < 1 or end > 65535 or start > end:
                        raise SchemaError(
                            f"{name}: диапазон портов вне 1..65535: {token!r}"
                        )
                else:
                    if not (token.isascii() and token.isdigit()):
                        raise SchemaError(
                            f"{name}: ожидается список портов, например 80,443,8000-8100"
                        )
                    port = int(token)
                    if port < 1 or port > 65535:
                        raise SchemaError(
                            f"{name}: порт вне диапазона 1..65535: {token!r}"
                        )
    elif kind == "enum":
        if value not in meta.get("options", []):
            raise SchemaError(f"{name}: недопустимое значение {value!r}")
    elif kind == "textarea":
        if len(value) > 200_000:
            raise SchemaError(f"{name}: слишком большой текст")
        if "\x00" in value or "\r" in value:
            raise SchemaError(f"{name}: недопустимые управляющие символы")
        if "`" in value or "$(" in value:
            raise SchemaError(
                f"{name}: подстановка команд ($(...) или обратные кавычки) недопустима"
            )
    elif kind == "raw":
        if len(value) > 4096:
            raise SchemaError(f"{name}: значение слишком длинное")
        if "\n" in value or "\r" in value or "\x00" in value:
            raise SchemaError(f"{name}: перевод строки недопустим")
    else:
        if len(value) > 4096:
            raise SchemaError(f"{name}: значение слишком длинное")
        if "\n" in value or "\r" in value or "\x00" in value:
            raise SchemaError(f"{name}: перевод строки недопустим")
        if "`" in value or "$(" in value:
            raise SchemaError(
                f"{name}: подстановка команд ($(...) или обратные кавычки) недопустима"
            )
    return value
