import subprocess

import pytest

from app import config_store
from app.config_store import ConfigError, ConfigStore

VALID = 'NFQWS2_OPT="--name=a --lua-desync=fake"\n'


@pytest.fixture()
def store(tmp_path):
    path = tmp_path / "config"
    path.write_text(VALID, encoding="utf-8")
    return ConfigStore(str(path))


def test_valid_config_is_written_with_backup(store):
    store.write(VALID.replace("fake", "multisplit"))
    assert "multisplit" in store.path.read_text(encoding="utf-8")
    assert any(p.name.startswith("config.bak.") for p in store.path.parent.iterdir())


def test_syntax_error_is_rejected_and_file_untouched(store):
    with pytest.raises(ConfigError, match="Синтаксис"):
        store.write('NFQWS2_OPT="unclosed\n')
    assert store.path.read_text(encoding="utf-8") == VALID


def test_missing_sh_refuses_write_instead_of_skipping_check(store, monkeypatch):
    def no_sh(*args, **kwargs):
        raise FileNotFoundError("sh")

    monkeypatch.setattr(config_store.subprocess, "run", no_sh)
    with pytest.raises(ConfigError, match="sh"):
        store.write(VALID.replace("fake", "other"))
    assert store.path.read_text(encoding="utf-8") == VALID


def test_check_timeout_refuses_write(store, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="sh", timeout=10)

    monkeypatch.setattr(config_store.subprocess, "run", slow)
    with pytest.raises(ConfigError, match="вовремя"):
        store.write(VALID)
