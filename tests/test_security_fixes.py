import base64
import os
import tarfile

import pytest
from fastapi.testclient import TestClient

from app import backups, main
from app.config_model import encode_assignment
from app.config_schema import SchemaError, validate_value
from app.strategies import (
    Strategy,
    StrategyError,
    StrategySet,
    serialize_strategy_set,
    validate_global_lines,
    validate_port_spec,
    validate_strategy_lines,
)


def _auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.mark.parametrize(
    "bad_name",
    [
        "$(touch /tmp/pwn)",
        "`id`",
        "bad$HOME",
        "line1\nline2",
        "line1\rline2",
        "null\x00byte",
    ],
)
def test_strategy_name_rejects_shell_injection(bad_name):
    data = StrategySet(
        strategies=[Strategy(name=bad_name, lines=["--filter-tcp=443"])]
    )
    with pytest.raises(StrategyError):
        serialize_strategy_set(data)


@pytest.mark.parametrize(
    "bad_line",
    [
        "--filter-tcp=443\n--new",
        "--filter-tcp=443\r--extra",
        "--filter-tcp=443\x00",
    ],
)
def test_strategy_and_global_lines_reject_embedded_newlines(bad_line):
    with pytest.raises(StrategyError):
        validate_strategy_lines([bad_line])
    with pytest.raises(StrategyError):
        validate_global_lines([bad_line])


def test_encode_assignment_escapes_backticks_and_dollars_in_multiline():
    encoded = encode_assignment("NFQWS2_OPT", "--a=`id`\n--b=$(id)\n--c=$VAR")
    assert "\\`id\\`" in encoded
    assert "\\$(id)" in encoded
    assert "\\$VAR" in encoded


def test_config_schema_blocks_command_substitution_in_non_raw_fields():
    with pytest.raises(SchemaError):
        validate_value("IPSET_HOOK", "$(touch /tmp/pwn)", {"type": "string"})
    with pytest.raises(SchemaError):
        validate_value("IPSET_HOOK", "`id`", {"type": "string"})
    with pytest.raises(SchemaError):
        validate_value("NFQWS2_OPT", "$(id)", {"type": "textarea"})
    # raw-параметры по-прежнему допускают shell-выражения из config.default
    assert (
        validate_value(
            "NFQWS2_TCP_PKT_OUT",
            "$((6+$AUTOHOSTLIST_RETRANS_THRESHOLD))",
            {"type": "raw"},
        )
        == "$((6+$AUTOHOSTLIST_RETRANS_THRESHOLD))"
    )


@pytest.mark.parametrize(
    "bad_port",
    ["80;id", "$(id)", "80\n443", "0", "70000", "80-443-8080", "8_0", "+80"],
)
def test_validate_port_spec_rejects_invalid_and_injection(bad_port):
    with pytest.raises(StrategyError):
        validate_port_spec(bad_port)


def test_validate_port_spec_accepts_valid():
    assert validate_port_spec("80, 443, 8000-8100") == "80,443,8000-8100"
    assert validate_port_spec("") == ""


def test_strategies_endpoint_rejects_injected_ports_and_name(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.write_text(
        'NFQWS2_PORTS_TCP=80,443\nNFQWS2_PORTS_UDP=443\nNFQWS2_OPT="--filter-tcp=443"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "config_store", main.ConfigStore(str(cfg)))

    with TestClient(main.app) as client:
        bad_ports = client.put(
            "/api/strategies",
            json={
                "strategies": [{"name": "ok", "lines": ["--filter-tcp=443"]}],
                "ports": {"tcp": "80;touch /tmp/pwn"},
                "merge_ports": False,
                "validate": False,
            },
            headers=_auth_header(),
        )
        assert bad_ports.status_code == 400

        bad_name = client.put(
            "/api/strategies",
            json={
                "strategies": [
                    {"name": "$(touch /tmp/pwn)", "lines": ["--filter-tcp=443"]}
                ],
                "validate": False,
            },
            headers=_auth_header(),
        )
        assert bad_name.status_code == 400


def test_data_archive_excludes_auth_json_and_preserves_password_on_restore(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "data"
    backup_root = tmp_path / "backups"
    cfg_path = tmp_path / "config"
    cfg_path.write_text('NFQWS2_OPT="--filter-tcp=443"\n', encoding="utf-8")

    (data_root / "presets").mkdir(parents=True)
    (data_root / "presets" / "p1.txt").write_text("--name=p1\n", encoding="utf-8")
    (data_root / "managed").mkdir(parents=True)
    auth_file = data_root / "managed" / "auth.json"
    auth_file.write_text('{"password": "live-secret"}\n', encoding="utf-8")

    monkeypatch.setattr(backups, "DATA_ROOT", data_root)
    monkeypatch.setattr(backups, "BACKUP_ROOT", backup_root)
    monkeypatch.setattr(backups, "CONFIG_PATH", cfg_path)

    info = backups.create_data_archive()
    archive_path = backup_root / info["data"]
    assert archive_path.is_file()
    if os.name == "posix":
        assert oct(archive_path.stat().st_mode & 0o777) == "0o600"

    with tarfile.open(archive_path, "r:gz") as tar:
        names = tar.getnames()
    assert not any(name.endswith("managed/auth.json") for name in names)

    # Имитируем старый архив, содержащий чужой auth.json, и проверяем восстановление
    extracted = tmp_path / "extracted"
    (extracted / "zapret2" / "presets").mkdir(parents=True)
    (extracted / "zapret2" / "presets" / "restored.txt").write_text(
        "--name=restored\n", encoding="utf-8"
    )
    (extracted / "zapret2" / "managed").mkdir(parents=True)
    (extracted / "zapret2" / "managed" / "auth.json").write_text(
        '{"password": "stale-password"}\n', encoding="utf-8"
    )

    backups.replace_data_root(extracted)
    assert (data_root / "presets" / "restored.txt").is_file()
    assert auth_file.read_text(encoding="utf-8") == '{"password": "live-secret"}\n'
    if os.name == "posix":
        assert oct(auth_file.stat().st_mode & 0o777) == "0o600"
