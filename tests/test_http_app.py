import base64
import json

import pytest
from fastapi.testclient import TestClient

from app import main, presets
from app.update import UpdateError


@pytest.fixture()
def client():
    with TestClient(main.app) as test_client:
        yield test_client


def auth_header(user: str = "admin", password: str = "test-password-123") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def test_protected_endpoint_requires_auth(client):
    response = client.get("/api/status")
    assert response.status_code == 401
    assert "Basic" in response.headers["WWW-Authenticate"]


def test_health_is_open_for_container_healthcheck(client):
    assert client.get("/api/health").status_code == 200


def test_protected_endpoint_accepts_valid_credentials(client):
    response = client.get("/api/status", headers=auth_header())
    assert response.status_code == 200
    assert response.json()["mode"] == "mock"


def test_wrong_password_is_rejected(client):
    assert client.get("/api/status", headers=auth_header(password="bad")).status_code == 401


def test_security_headers_are_set_on_every_response(client):
    response = client.get("/api/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    csp = response.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp
    assert "'unsafe-inline'" not in csp


def test_static_assets_are_served(client):
    headers = auth_header()
    css = client.get("/static/style.css", headers=headers)
    assert css.status_code == 200
    assert "css" in css.headers["content-type"]
    js = client.get("/static/app.js", headers=headers)
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    icon = client.get("/static/favicon.svg", headers=headers)
    assert icon.status_code == 200
    assert "svg" in icon.headers["content-type"]
    # без авторизации статика тоже закрыта
    assert client.get("/static/app.js").status_code == 401


def test_security_headers_are_set_on_401(client):
    assert client.get("/api/status").headers["X-Frame-Options"] == "DENY"


def test_convert_rejects_oversized_upload_before_parsing(client):
    big = b"a" * (2 * 1024 * 1024 + 10)
    response = client.post(
        "/api/presets/convert",
        files={"file": ("big.txt", big, "text/plain")},
        headers=auth_header(),
    )
    assert response.status_code == 413
    assert "лимит 2000000 байт" in response.json()["detail"]


def test_update_requires_explicit_confirmation(client):
    response = client.post("/api/update", json={"confirm": "yes"}, headers=auth_header())
    assert response.status_code == 400


def test_update_returns_202_immediately(client, monkeypatch):
    started = []
    monkeypatch.setattr(main.updater, "start", lambda tag, force=False: started.append(tag))
    response = client.post(
        "/api/update",
        json={"tag": "v1.0.8", "confirm": "UPDATE"},
        headers=auth_header(),
    )
    assert response.status_code == 202
    assert response.json() == {"started": True, "tag": "v1.0.8", "force": False}
    assert started == ["v1.0.8"]


def test_update_conflict_returns_409(client, monkeypatch):
    def busy(tag, force=False):
        raise UpdateError("Обновление уже выполняется")

    monkeypatch.setattr(main.updater, "start", busy)
    response = client.post("/api/update", json={"confirm": "UPDATE"}, headers=auth_header())
    assert response.status_code == 409
    assert "уже выполняется" in response.json()["detail"]


def test_update_status_is_exposed(client):
    response = client.get("/api/update/status", headers=auth_header())
    assert response.status_code == 200
    assert "running" in response.json()


def test_preset_remote_sources_and_sync_endpoints(client, monkeypatch):
    sources_resp = client.get("/api/presets/sources", headers=auth_header())
    assert sources_resp.status_code == 200
    ids = {item["id"] for item in sources_resp.json()["sources"]}
    assert {"zapretgui", "magisk-zapret2", "zui", "zapret2-youtube-discord"} <= ids

    bad = client.post(
        "/api/presets/sync",
        json={"source": "no-such-source", "overwrite": False},
        headers=auth_header(),
    )
    assert bad.status_code == 400

    bad_check = client.post(
        "/api/presets/check",
        json={"source": "no-such-source"},
        headers=auth_header(),
    )
    assert bad_check.status_code == 400


def test_check_stream_endpoint_streams_progress(client, monkeypatch):
    def fake(source, progress=None):
        if progress:
            progress(
                {
                    "stage": "download",
                    "message": "скачивание",
                    "fraction": 0.1,
                    "current": None,
                    "total": None,
                }
            )
            progress(
                {
                    "stage": "done",
                    "message": "готово",
                    "fraction": 1.0,
                    "current": 1,
                    "total": 1,
                }
            )
        return {
            "source": source,
            "presets": 1,
            "new": 0,
            "changed": 0,
            "unchanged": 1,
            "unknown": 0,
            "errors": 0,
        }

    monkeypatch.setattr(main, "check_remote_presets", fake)
    response = client.post(
        "/api/presets/check/stream",
        json={"source": "zapretgui"},
        headers=auth_header(),
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert [event["type"] for event in events] == ["progress", "progress", "result"]
    assert events[0]["message"] == "скачивание"
    assert events[-1]["data"]["unchanged"] == 1


def test_sync_stream_endpoint_streams_progress(client, monkeypatch):
    def fake(
        source,
        overwrite=False,
        validator=None,
        progress=None,
        allow_source_switch=False,
    ):
        if progress:
            progress(
                {
                    "stage": "import",
                    "message": "импорт 1/1",
                    "fraction": 1.0,
                    "current": 1,
                    "total": 1,
                }
            )
        return {
            "source": source,
            "imported": [{"name": "x"}],
            "skipped": [],
            "errors": [],
            "assets_used": 0,
            "assets_copied": 0,
        }

    monkeypatch.setattr(main, "sync_remote_presets", fake)
    response = client.post(
        "/api/presets/sync/stream",
        json={"source": "zapretgui", "overwrite": False},
        headers=auth_header(),
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert [event["type"] for event in events] == ["progress", "result"]
    assert events[-1]["data"]["imported"][0]["name"] == "x"


def test_presets_api_scopes_by_set(client):
    presets.save_preset("api-set-check", "--name=x\n", "zui")

    listing = client.get("/api/presets", headers=auth_header()).json()
    ids = {item["id"] for item in listing["presets"]}
    assert "zui/api-set-check" in ids
    sets = {item["id"]: item for item in listing["sets"]}
    assert sets["zui"]["count"] >= 1
    assert sets["zui"]["title"] == "ZUI"

    one = client.get(
        "/api/presets/api-set-check?set=zui", headers=auth_header()
    )
    assert one.status_code == 200
    assert one.json()["set"] == "zui"
    assert one.json()["id"] == "zui/api-set-check"

    # То же имя в другом наборе — отдельный пресет, а не тот же самый.
    wrong = client.get("/api/presets/api-set-check", headers=auth_header())
    assert wrong.status_code == 404

    deleted = client.delete(
        "/api/presets/api-set-check?set=zui", headers=auth_header()
    )
    assert deleted.status_code == 200
    assert deleted.json()["set"] == "zui"


def test_import_stream_endpoint_streams_progress(client, monkeypatch):
    def fake(
        data,
        overwrite=False,
        validator=None,
        progress=None,
        set_id="local",
    ):
        if progress:
            progress(
                {
                    "stage": "import",
                    "message": "импорт 1/1",
                    "fraction": 1.0,
                    "current": 1,
                    "total": 1,
                }
            )
        return {
            "imported": [],
            "skipped": [],
            "errors": [],
            "assets_used": 0,
            "assets_copied": 0,
        }

    monkeypatch.setattr(main, "import_zip", fake)
    response = client.post(
        "/api/presets/import/stream",
        files={"file": ("x.zip", b"PK\x03\x04", "application/zip")},
        data={"overwrite": "false"},
        headers=auth_header(),
    )
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert [event["type"] for event in events] == ["progress", "result"]


def test_password_change_validates_and_updates_auth(client):
    original = main.AUTH
    try:
        # Неверный текущий пароль -> 400
        bad_curr = client.post(
            "/api/auth/password",
            json={"current_password": "wrong", "new_password": "valid-pass"},
            headers=auth_header(),
        )
        assert bad_curr.status_code == 400

        # Слишком короткий (<5) и слишком длинный (>12) -> 400
        for invalid in ("1234", "1234567890123"):
            resp = client.post(
                "/api/auth/password",
                json={
                    "current_password": "test-password-123",
                    "new_password": invalid,
                },
                headers=auth_header(),
            )
            assert resp.status_code == 400

        # Валидный пароль (5..12 любых символов, включая спецсимволы и кириллицу)
        new_pw = "П@р0ль!#9"
        ok = client.post(
            "/api/auth/password",
            json={
                "current_password": "test-password-123",
                "new_password": new_pw,
            },
            headers=auth_header(),
        )
        assert ok.status_code == 200
        assert ok.json() == {"ok": True, "user": "admin"}

        # Старый пароль больше не подходит, новый — работает
        assert client.get("/api/status", headers=auth_header()).status_code == 401
        assert (
            client.get(
                "/api/status", headers=auth_header(password=new_pw)
            ).status_code
            == 200
        )
    finally:
        main.AUTH = original
