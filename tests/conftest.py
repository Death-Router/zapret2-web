"""Общая настройка окружения для тестов.

app.main читает окружение при импорте, поэтому переменные задаются до импорта.
Все пути указывают во временный каталог, системные каталоги не трогаются.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TMP_ROOT = Path(tempfile.mkdtemp(prefix="z2w-tests-"))

os.environ.update(
    {
        "CONTROL_MODE": "mock",
        "WEB_USER": "admin",
        "WEB_PASSWORD": "test-password-123",
        "ZAPRET_CONFIG_PATH": str(TMP_ROOT / "host" / "opt" / "zapret2" / "config"),
        "ZAPRET_DATA_ROOT": str(TMP_ROOT / "data"),
        "ZAPRET_BACKUP_ROOT": str(TMP_ROOT / "backups"),
        "ZAPRET_INSTALL_DIR": "/opt/zapret2",
        "ZAPRET_BIN": str(TMP_ROOT / "nfqws2"),
    }
)
