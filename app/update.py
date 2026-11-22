"""Проверка обновлений zapret2 по GitHub Releases."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

GITHUB_API = "https://api.github.com/repos/bol-van/zapret2/releases/latest"


class UpdateError(RuntimeError):
    """Не удалось проверить или выполнить обновление."""


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.search(r"v?(\d+(?:\.\d+)*)", text or "")
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def check_updates(current: str, timeout: float = 10.0) -> dict:
    request = urllib.request.Request(
        GITHUB_API,
        headers={
            "User-Agent": "zapret2-web/0.2",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise UpdateError(f"Не удалось проверить обновления: {exc}") from exc

    latest = (data.get("tag_name") or "").strip()
    available = bool(latest) and _version_tuple(latest) > _version_tuple(current)
    return {
        "current": current,
        "latest": latest,
        "update_available": available,
        "url": data.get("html_url"),
        "published_at": data.get("published_at"),
    }
