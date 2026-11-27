import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main, presets
from app.auth import load_auth_settings, save_persisted_password
from app.update import UpdateError, Updater


def _auth_header() -> dict:
    import base64

    token = base64.b64encode(b"admin:test-password-123").decode()
    return {"Authorization": f"Basic {token}"}


def test_unique_name_respects_length_limit():
    long_name = "x" * presets.MAX_PRESET_NAME_LEN
    used = {long_name}
    candidate = presets._unique_name(long_name, used)
    assert len(candidate) <= presets.MAX_PRESET_NAME_LEN
    assert candidate.endswith("-2")
    assert candidate not in used


def test_reserved_preset_name_is_rejected():
    with pytest.raises(presets.PresetError, match="зарезервировано"):
        presets._safe_name("sources")
    with pytest.raises(presets.PresetError, match="зарезервировано"):
        presets._safe_name("Sources")


def test_preset_path_resolves_case_insensitively(tmp_path, monkeypatch):
    local = tmp_path / "local"
    local.mkdir(parents=True)
    (local / "Foo.TXT").write_text("--name=s1\n", encoding="utf-8")
    monkeypatch.setattr(presets, "PRESETS_DIR", tmp_path)

    assert presets.preset_path("foo").name == "Foo.TXT"
    assert presets.read_preset("foo")["content"] == "--name=s1\n"

    # При двух совпадениях регистр учитывается строго: берём точное имя.
    (local / "foo.txt").write_text("--name=s2\n", encoding="utf-8")
    assert presets.preset_path("foo").name == "foo.txt"


def test_persisted_password_ignored_for_another_user(tmp_path):
    save_persisted_password(tmp_path, "alice", "alice-pw-1")
    settings = load_auth_settings(
        {
            "ZAPRET_DATA_ROOT": str(tmp_path),
            "WEB_USER": "bob",
            "WEB_PASSWORD": "bob-env-pw",
        }
    )
    assert settings.password == "bob-env-pw"

    same = load_auth_settings(
        {"ZAPRET_DATA_ROOT": str(tmp_path), "WEB_USER": "alice"}
    )
    assert same.password == "alice-pw-1"


@pytest.mark.parametrize(
    ("left", "right"),
    [("v1.0", "v1.0.0"), ("1.0.0", "1.0"), ("v2.1", "v2.1.0")],
)
def test_version_tuple_ignores_trailing_zeroes(left, right):
    from app import update as update_module

    assert update_module._version_tuple(left) == update_module._version_tuple(right)


def test_request_json_rejects_oversized_response(monkeypatch):
    from app import update as update_module

    class BigResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    payload = b"{" + b" " * (update_module._MAX_JSON + 10) + b"}"
    monkeypatch.setattr(
        update_module.urllib.request,
        "urlopen",
        lambda *_a, **_kw: BigResponse(payload),
    )
    with pytest.raises(UpdateError, match="слишком большой"):
        update_module._request_json("https://example.test", 1.0)


def test_download_removes_part_file_on_size_error(tmp_path, monkeypatch):
    from app import update as update_module

    class OversizeHeaders:
        def get(self, name):
            return str(update_module._MAX_DOWNLOAD + 1)

    class OversizeResponse(io.BytesIO):
        headers = OversizeHeaders()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        update_module.urllib.request,
        "urlopen",
        lambda *_a, **_kw: OversizeResponse(b""),
    )
    target = tmp_path / "release.tar.gz"
    with pytest.raises(UpdateError, match="слишком большой"):
        update_module._download(
            "https://example.test/x", target, None, 1.0
        )
    assert not target.exists()
    assert not list(tmp_path.glob("*.part"))


def _make_updater(tmp_path, control):
    return Updater(
        control,
        validator=None,
        host_root=tmp_path / "host",
        data_root=tmp_path / "data",
        backup_root=tmp_path / "backups",
    )


class _Control:
    mode = "mock"

    def __init__(self, state="active", sub_state="running"):
        self.state = state
        self.sub_state = sub_state

    def status(self):
        return {"state": self.state, "sub_state": self.sub_state}

    def action(self, _name):
        return self.status()


def test_backup_units_uses_collision_suffix(tmp_path, monkeypatch):
    from app import update as update_module

    monkeypatch.setattr(update_module, "_now", lambda: "20260101-000000")
    updater = _make_updater(tmp_path, _Control())
    backup_root = updater.backup_root
    backup_root.mkdir(parents=True)
    (backup_root / "units-20260101-000000").mkdir()

    source = tmp_path / "zapret2.service"
    source.write_text("[Unit]\n", encoding="utf-8")
    destination = tmp_path / "etc" / "zapret2.service"
    destination.parent.mkdir(parents=True)
    destination.write_text("[Unit]\n", encoding="utf-8")

    backups = updater._backup_units([(source, destination)])
    assert len(backups) == 1
    assert (backup_root / "units-20260101-000000-1" / "zapret2.service").is_file()


def test_overlay_preserved_keeps_ipset_user_files(tmp_path):
    updater = _make_updater(tmp_path, _Control())
    old = tmp_path / "host" / "opt" / "zapret2"
    new = tmp_path / "host" / "opt" / "zapret2.new"
    (old / "ipset").mkdir(parents=True)
    new.mkdir(parents=True)
    (old / "ipset" / "zapret-ip-user.txt").write_text(
        "1.2.3.4\n", encoding="utf-8"
    )

    preserved = updater._overlay_preserved(old, new)
    assert "ipset/zapret-ip-user.txt" in preserved
    assert (new / "ipset" / "zapret-ip-user.txt").read_text(
        encoding="utf-8"
    ) == "1.2.3.4\n"


def test_wait_state_accepts_oneshot_exited(tmp_path):
    updater = _make_updater(tmp_path, _Control(state="active", sub_state="exited"))
    updater._wait_state({"active"}, 0.5, "start")


def test_docs_and_openapi_are_disabled():
    with TestClient(main.app) as client:
        headers = _auth_header()
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path, headers=headers).status_code == 404


def test_frontend_low_priority_guards():
    root = Path(__file__).resolve().parents[1]
    app_js = (root / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "logsPending" in app_js
    assert "backup-section-title" in app_js
    assert "canChangePassword" in app_js
    assert "style.cssText" not in app_js

    css = (root / "app" / "static" / "style.css").read_text(encoding="utf-8")
    assert "pulse-amber" in css
    assert "#strategy-body.drag" in css
    assert css.count("@media (max-width: 560px)") == 1

    script = (root / "scripts" / "build-image.sh").read_text(encoding="utf-8")
    assert "[Yy]([Ee][Ss])?" in script
    assert "realpath -m" in script

    installer = (root / "scripts" / "install-router.sh").read_text(encoding="utf-8")
    assert '"${actual,,}"' in installer
