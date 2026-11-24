import pytest

from app import control
from app.control import ServiceControl, Settings


def make(service="zapret2", mode="auto"):
    return Settings(
        service=service, mode=mode, nsenter_target="1", timeout=20.0, bin_path="/x"
    )


def test_explicit_mock_mode_is_allowed():
    assert ServiceControl(make(mode="mock")).mode == "mock"


def test_explicit_nsenter_mode_is_allowed():
    assert ServiceControl(make(mode="nsenter")).mode == "nsenter"


def test_auto_resolves_to_nsenter_when_host_systemd_visible(monkeypatch):
    monkeypatch.setattr(control.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(control, "_host_systemd_visible", lambda: True)
    assert ServiceControl(make(mode="auto")).mode == "nsenter"


def test_auto_falls_back_to_systemctl(monkeypatch):
    monkeypatch.setattr(control, "_host_systemd_visible", lambda: False)

    def which(name):
        return "/usr/bin/systemctl" if name == "systemctl" else None

    monkeypatch.setattr(control.shutil, "which", which)
    assert ServiceControl(make(mode="auto")).mode == "systemctl"


def test_auto_raises_instead_of_silent_mock(monkeypatch):
    monkeypatch.setattr(control.shutil, "which", lambda name: None)
    monkeypatch.setattr(control, "_host_systemd_visible", lambda: False)
    with pytest.raises(ValueError, match="CONTROL_MODE=auto"):
        ServiceControl(make(mode="auto"))
