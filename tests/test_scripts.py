import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL_SCRIPTS = sorted((ROOT / "scripts").glob("*.sh"))


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
@pytest.mark.parametrize("script", SHELL_SCRIPTS, ids=lambda p: p.name)
def test_shell_script_syntax(script):
    result = subprocess.run(
        ["bash", "-n", str(script)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_installer_declares_locals_in_validate_config():
    text = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    body = text.split("validate_config() {", 1)[1].split("\n}\n", 1)[0]
    assigned = {
        line.split("=", 1)[0].strip()
        for line in body.splitlines()
        if line.strip().startswith("actual=")
    }
    assert assigned == {"actual"}
    assert "local key value zapret_dir host_config actual" in body
