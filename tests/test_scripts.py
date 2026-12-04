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


def test_installer_stores_password_in_secret_file():
    text = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert "secrets/web_password" in text or 'secrets_dir/web_password' in text
    assert 'install -d -m 700 "$secrets_dir"' in text
    assert 'CFG[WEB_PASSWORD_FILE]="/run/secrets/web_password"' in text
    assert 'WEB_PASSWORD_FILE: "${WEB_PASSWORD_FILE}"' in text
    assert 'WEB_AUTH_DISABLED: "${WEB_AUTH_DISABLED}"' in text
    assert '"${INSTALL_DIR}/secrets:/run/secrets:ro"' in text


@pytest.mark.parametrize("name", ["build-image.sh", "install-router.sh"])
def test_gen_password_avoids_sigpipe_pattern(name):
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    assert "tr -dc 'A-Za-z0-9' < /dev/urandom | head -c" not in text
    assert "dd if=/dev/urandom" in text


@pytest.mark.skipif(shutil.which("bash") is None, reason="нужен bash")
@pytest.mark.parametrize("name", ["build-image.sh", "install-router.sh"])
def test_gen_password_runs_cleanly_under_pipefail(name):
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    body = "gen_password() {" + text.split("gen_password() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    cmd = f"set -euo pipefail\n{body}gen_password\n"
    result = subprocess.run(
        ["bash", "-c", cmd], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert len(result.stdout) == 12
    assert result.stdout.isalnum()


def test_scripts_protect_password_and_quote_yaml():
    installer = (ROOT / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert 'WEB_PASSWORD: "${WEB_PASSWORD}"' in installer
    assert "umask 077 && render_env" in installer

    build_sh = (ROOT / "scripts" / "build-image.sh").read_text(encoding="utf-8")
    assert 'chmod 600 "$ARCHIVE_PATH"' in build_sh
    assert "WEB_PASSWORD='%s'" in build_sh

    build_ps1 = (ROOT / "scripts" / "build-image.ps1").read_text(encoding="utf-8")
    assert '"WEB_PASSWORD=\'$WebPassword\'"' in build_ps1
    assert "mkdir -p -m 700 $bundleRemote" in build_ps1
    assert "rm -rf $bundleRemote" in build_ps1

    deploy_ps1 = (ROOT / "scripts" / "deploy-image.ps1").read_text(encoding="utf-8")
    assert '$RemoteDir -eq "/"' in deploy_ps1
    assert "Remove-Item $tar" in deploy_ps1
    assert "finally" in deploy_ps1
