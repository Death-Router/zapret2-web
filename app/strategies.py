"""Стратегии nfqws2: разбор NFQWS2_OPT, сериализация, merge портов."""

from __future__ import annotations

from dataclasses import dataclass, field


class StrategyError(ValueError):
    """Некорректная стратегия или список стратегий."""


@dataclass
class Strategy:
    name: str
    lines: list[str] = field(default_factory=list)


@dataclass
class StrategySet:
    global_lines: list[str] = field(default_factory=list)
    strategies: list[Strategy] = field(default_factory=list)


def _trim_blank(lines: list[str]) -> list[str]:
    result = list(lines)
    while result and not result[0].strip():
        result.pop(0)
    while result and not result[-1].strip():
        result.pop()
    return result


def _name_from_lines(lines: list[str]) -> str:
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("--name="):
            return stripped.split("=", 1)[1].strip()
    return ""


def _split_blocks(lines: list[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("--new"):
            if current:
                blocks.append(_trim_blank(current))
                current = []
            continue
        if stripped:
            current.append(line.rstrip())
    if current:
        blocks.append(_trim_blank(current))
    return [block for block in blocks if block]


_PROFILE_START_PREFIXES = (
    "--name=",
    "--new",
    "--filter-",
    "--hostlist",
    "--ipset",
    "--payload",
    "--out-range",
    "--in-range",
    "--lua-desync",
    "--template",
    "--skip",
)


def parse_strategy_options(text: str) -> StrategySet:
    lines = text.splitlines()
    first_profile = next(
        (
            index
            for index, line in enumerate(lines)
            if line.strip().startswith(_PROFILE_START_PREFIXES)
        ),
        None,
    )

    if first_profile is None:
        blocks = _split_blocks(lines)
        strategies = [
            Strategy(
                name=_name_from_lines(block) or f"Стратегия {index + 1}",
                lines=block,
            )
            for index, block in enumerate(blocks)
        ]
        return StrategySet(global_lines=[], strategies=strategies)

    global_lines = _trim_blank([line.rstrip() for line in lines[:first_profile]])
    blocks = _split_blocks([line.rstrip() for line in lines[first_profile:]])
    strategies = [
        Strategy(
            name=_name_from_lines(block) or f"Стратегия {index + 1}",
            lines=block,
        )
        for index, block in enumerate(blocks)
    ]
    return StrategySet(global_lines=global_lines, strategies=strategies)


def validate_strategy_lines(lines: list[str]) -> None:
    if not lines:
        raise StrategyError("Стратегия пуста")
    if len(lines) > 5000:
        raise StrategyError("Слишком много строк в стратегии")
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("--new"):
            raise StrategyError(
                "Внутри стратегии не должно быть --new: блоки разделяются автоматически"
            )
        if not stripped.startswith("--"):
            raise StrategyError(
                f"Строка должна начинаться с --: {stripped[:100]}"
            )
        if "\x00" in stripped:
            raise StrategyError("Недопустимый нулевой байт")
        if "`" in stripped or "$(" in stripped:
            raise StrategyError(
                "Подстановка команд ($(...) или обратные кавычки) недопустима"
            )


def validate_global_lines(lines: list[str]) -> None:
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("--new"):
            raise StrategyError("В глобальных опциях не должно быть --new")
        if not stripped.startswith("--"):
            raise StrategyError(
                f"Глобальная строка должна начинаться с --: {stripped[:100]}"
            )
        if "`" in stripped or "$(" in stripped:
            raise StrategyError(
                "Подстановка команд ($(...) или обратные кавычки) недопустима"
            )


def serialize_strategy_set(data: StrategySet) -> str:
    if len(data.strategies) > 500:
        raise StrategyError("Слишком много стратегий")

    global_lines = _trim_blank(
        [line.rstrip() for line in data.global_lines]
    )
    blocks: list[list[str]] = []
    for strategy in data.strategies:
        lines = _trim_blank(
            [
                line.rstrip()
                for line in strategy.lines
                if line.strip() and not line.strip().startswith("--name=")
            ]
        )
        validate_strategy_lines(lines)
        name = (strategy.name or "").strip()
        if "\n" in name or "\x00" in name:
            raise StrategyError("Недопустимое имя стратегии")
        if name:
            lines.insert(0, f"--name={name}")
        blocks.append(lines)

    output: list[str] = []
    if global_lines:
        output.extend(global_lines)
        if blocks:
            output.append("")
    for index, block in enumerate(blocks):
        if index:
            output.extend(["--new", ""])
        output.extend(block)
        output.append("")
    return "\n".join(_trim_blank(output))


def summarize(strategy: Strategy) -> dict:
    filters: list[str] = []
    hostlists = 0
    ipsets = 0
    desync = 0
    out_range = None
    payload = None
    for line in strategy.lines:
        stripped = line.strip()
        if stripped.startswith("--filter-"):
            filters.append(stripped)
        elif stripped.startswith("--hostlist"):
            hostlists += 1
        elif stripped.startswith("--ipset"):
            ipsets += 1
        elif stripped.startswith("--lua-desync="):
            desync += 1
        elif stripped.startswith("--out-range="):
            out_range = stripped.split("=", 1)[1]
        elif stripped.startswith("--payload="):
            payload = stripped.split("=", 1)[1]
    return {
        "filters": filters,
        "hostlists": hostlists,
        "ipsets": ipsets,
        "desync": desync,
        "out_range": out_range,
        "payload": payload,
    }


def _parse_port_intervals(text: str) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    for token in (text or "").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            if "-" in token:
                start_text, end_text = token.split("-", 1)
                start, end = int(start_text), int(end_text)
            else:
                start = end = int(token)
        except ValueError as exc:
            raise StrategyError(f"Некорректный порт: {token!r}") from exc
        if start > end:
            start, end = end, start
        if start < 0 or end > 65535:
            raise StrategyError(f"Порт вне диапазона: {token!r}")
        intervals.append((start, end))
    return intervals


def merge_ports(current: str, needed: str) -> str:
    intervals = _parse_port_intervals(current) + _parse_port_intervals(needed)
    if not intervals:
        return ""
    intervals.sort()
    merged: list[tuple[int, int]] = [intervals[0]]
    for start, end in intervals[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + 1:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return ",".join(
        str(start) if start == end else f"{start}-{end}"
        for start, end in merged
    )
