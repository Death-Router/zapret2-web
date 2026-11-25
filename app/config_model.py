"""Разбор конфига zapret2 на параметры с сохранением комментариев и порядка."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_ASSIGN_RE = re.compile(r"^(#?)([A-Z][A-Z0-9_]*)=(.*)$")
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_@%+=:,./-]*$")


@dataclass
class ParamEntry:
    name: str
    start: int
    end: int
    active: bool
    value: str
    multiline: bool = False
    comments: list[str] = field(default_factory=list)


def _decode_scalar(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
        text = text.replace('\\"', '"').replace("\\\\", "\\")
    return text


def _decode_multiline(raw: str, lines: list[str], start: int, end: int) -> str:
    parts: list[str] = []
    first = raw[1:]
    if first:
        parts.append(first)
    parts.extend(lines[start + 1 : end])
    last = lines[end].rstrip()
    if last.endswith('"'):
        last = last[:-1]
    if last:
        parts.append(last)
    return "\n".join(parts)


def encode_scalar(value: str) -> str:
    if value == "":
        return '""'
    if _SAFE_VALUE.fullmatch(value):
        return value
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`")
    )
    return f'"{escaped}"'


def encode_assignment(name: str, value: str) -> str:
    if "\n" in value:
        body = (
            value.strip("\n")
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("`", "\\`")
            .replace("$", "\\$")
        )
        return f'{name}="\n{body}\n"'
    return f"{name}={encode_scalar(value)}"


class ConfigModel:
    def __init__(self, text: str) -> None:
        self._text = text
        self.lines = text.splitlines()
        self.entries: list[ParamEntry] = []
        self.by_name: dict[str, ParamEntry] = {}
        self._parse()

    def _parse(self) -> None:
        lines = self.lines
        i = 0
        while i < len(lines):
            match = _ASSIGN_RE.match(lines[i])
            if not match:
                i += 1
                continue

            active = match.group(1) != "#"
            name = match.group(2)
            raw = match.group(3)
            start = i
            multiline = False
            end = i

            if active and raw.startswith('"') and raw.count('"') == 1:
                j = i + 1
                while j < len(lines):
                    if lines[j].rstrip().endswith('"'):
                        break
                    j += 1
                if j < len(lines):
                    multiline = True
                    end = j

            value = (
                _decode_multiline(raw, lines, start, end)
                if multiline
                else _decode_scalar(raw)
            )

            comments: list[str] = []
            j = start - 1
            while j >= 0 and lines[j].startswith("#"):
                comments.append(lines[j])
                j -= 1
            comments.reverse()

            entry = ParamEntry(
                name=name,
                start=start,
                end=end,
                active=active,
                value=value,
                multiline=multiline,
                comments=comments,
            )
            self.entries.append(entry)
            current = self.by_name.get(name)
            if current is None or (active and not current.active):
                self.by_name[name] = entry

            i = end + 1

    def unique_entries(self) -> list[ParamEntry]:
        seen: set[str] = set()
        result: list[ParamEntry] = []
        for entry in self.entries:
            if entry.name in seen:
                continue
            seen.add(entry.name)
            result.append(self.by_name[entry.name])
        return result

    def values(self) -> dict[str, dict]:
        return {
            entry.name: {
                "value": entry.value,
                "active": entry.active,
                "multiline": entry.multiline,
            }
            for entry in self.unique_entries()
        }

    def apply(self, updates: dict[str, dict]) -> str:
        replacements: list[tuple[int, int, list[str]]] = []

        for name, update in updates.items():
            entry = self.by_name.get(name)
            if entry is None:
                continue

            enabled = bool(update.get("enabled", entry.active))
            value = str(update.get("value", entry.value))

            if not enabled:
                if not entry.active:
                    continue
                block = self.lines[entry.start : entry.end + 1]
                new_lines = ["#" + line for line in block]
            else:
                if entry.active and value == entry.value:
                    continue
                new_lines = encode_assignment(name, value).split("\n")

            replacements.append((entry.start, entry.end, new_lines))

        if not replacements:
            return self._text

        lines = list(self.lines)
        for start, end, new_lines in sorted(
            replacements, key=lambda item: item[0], reverse=True
        ):
            lines[start : end + 1] = new_lines

        result = "\n".join(lines)
        if self._text.endswith("\n"):
            result += "\n"
        return result
