from __future__ import annotations

from pathlib import Path

import pytest

from benchd_service.capabilities import BenchCapabilityRuntime, _CaptureSession, default_profile_path
from benchd_service.events import EventBus


class _FakeDetection:
    def __init__(self, *, esp32: bool, ppk2: bool, saleae: bool) -> None:
        self.esp32_available = esp32
        self.ppk2_available = ppk2
        self.saleae_available = saleae
        self.saleae_usb_present = False
        self.gpio_interface_available = esp32
        self.swd_interface_available = False
        self.swd_tooling_available = False
        self.stlink_probe_available = False
        self.esp32_candidates = tuple(["/dev/ttyUSB0"] if esp32 else [])
        self.ppk2_candidates = tuple(["/dev/ttyUSB1"] if ppk2 else [])
        self.saleae_usb_candidates = tuple()
        self.stlink_probe_serials = tuple()
        self.swd_tools_found = tuple()
        self.selected_esp32_port = "/dev/ttyUSB0" if esp32 else None
        self.selected_ppk2_port = "/dev/ttyUSB1" if ppk2 else None
        self.saleae_host = "127.0.0.1"
        self.saleae_port = 10430
        self.notes = tuple()

    def to_dict(self):
        return {
            "esp32_available": self.esp32_available,
            "ppk2_available": self.ppk2_available,
            "saleae_available": self.saleae_available,
            "saleae_usb_present": self.saleae_usb_present,
            "gpio_interface_available": self.gpio_interface_available,
            "swd_interface_available": self.swd_interface_available,
            "swd_tooling_available": self.swd_tooling_available,
            "stlink_probe_available": self.stlink_probe_available,
            "esp32_candidates": self.esp32_candidates,
            "ppk2_candidates": self.ppk2_candidates,
            "saleae_usb_candidates": self.saleae_usb_candidates,
            "stlink_probe_serials": self.stlink_probe_serials,
            "swd_tools_found": self.swd_tools_found,
            "selected_esp32_port": self.selected_esp32_port,
            "selected_ppk2_port": self.selected_ppk2_port,
            "saleae_host": self.saleae_host,
            "saleae_port": self.saleae_port,
            "notes": self.notes,
        }


class _FakeBackend:
    def __init__(self) -> None:
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _FakePpk2:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _make_runtime() -> BenchCapabilityRuntime:
    return BenchCapabilityRuntime(
        profile_path=default_profile_path(),
        esp32_port=None,
        ppk2_port=None,
        saleae_host="127.0.0.1",
        saleae_port=10430,
        event_bus=EventBus(),
        default_output_dir=Path("/tmp/benchd-tests"),
    )


def test_capability_matrix(monkeypatch) -> None:
    monkeypatch.setattr(
        "benchd_service.capabilities.HaloAutomatedBench.detect",
        lambda **_kwargs: _FakeDetection(esp32=True, ppk2=False, saleae=True),
    )

    runtime = _make_runtime()

    instruments = runtime.get_instruments(refresh=True)
    assert instruments["capabilities"]["uut.reset"] is True
    assert instruments["capabilities"]["power.source_set"] is False
    assert instruments["capabilities"]["capture.saleae.start"] is True
    assert "scenario.run" not in instruments["capabilities"]
    assert "study.run" not in instruments["capabilities"]
    assert instruments["selected"]["esp32_port"] == "/dev/ttyUSB0"


def test_refresh_uses_force_detect(monkeypatch) -> None:
    calls = {"count": 0}

    def _fake_detect(**_kwargs):
        calls["count"] += 1
        return _FakeDetection(esp32=False, ppk2=False, saleae=False)

    monkeypatch.setattr("benchd_service.capabilities.HaloAutomatedBench.detect", _fake_detect)

    runtime = _make_runtime()

    runtime.get_instruments(refresh=False)
    runtime.get_instruments(refresh=False)
    runtime.get_instruments(refresh=True)

    assert calls["count"] == 2


def test_get_capabilities_reports_connection_state(monkeypatch) -> None:
    monkeypatch.setattr(
        "benchd_service.capabilities.HaloAutomatedBench.detect",
        lambda **_kwargs: _FakeDetection(esp32=True, ppk2=True, saleae=True),
    )

    runtime = _make_runtime()
    runtime._ppk2 = _FakePpk2()

    capabilities = runtime.get_capabilities(refresh=True)
    assert capabilities["capabilities"]["uut.reset"]["available"] is True
    assert capabilities["capabilities"]["power.source_set"]["connected"] is True
    assert capabilities["capabilities"]["power.source_set"]["required_instrument"] == "ppk2"


def test_get_endpoints_exposes_control_surface(monkeypatch) -> None:
    monkeypatch.setattr(
        "benchd_service.capabilities.HaloAutomatedBench.detect",
        lambda **_kwargs: _FakeDetection(esp32=False, ppk2=False, saleae=False),
    )

    runtime = _make_runtime()
    payload = runtime.get_endpoints()

    paths = {item["path"] for item in payload["endpoints"]}
    assert "/v1/capabilities" in paths
    assert "/v1/endpoints" in paths
    assert "/v1/disconnect" in paths
    assert any(item["action"] == "uut.reset" for item in payload["actions"])


def test_invoke_action_rechecks_detection_before_connect(monkeypatch) -> None:
    calls = {"count": 0}

    def _fake_detect(**_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return _FakeDetection(esp32=False, ppk2=False, saleae=False)
        return _FakeDetection(esp32=True, ppk2=False, saleae=False)

    class _FakeWorkbench:
        def reset(self, duration_ms: int):
            return {"duration_ms": duration_ms}

    monkeypatch.setattr("benchd_service.capabilities.HaloAutomatedBench.detect", _fake_detect)

    runtime = _make_runtime()
    monkeypatch.setattr(runtime, "_ensure_workbench", lambda force_refresh=False: _FakeWorkbench())

    result = runtime.invoke_action("uut.reset", {"duration_ms": 80})

    assert result["ok"] is True
    assert calls["count"] >= 2


def test_disconnect_blocks_ppk2_if_capture_active_without_force(monkeypatch) -> None:
    monkeypatch.setattr(
        "benchd_service.capabilities.HaloAutomatedBench.detect",
        lambda **_kwargs: _FakeDetection(esp32=True, ppk2=True, saleae=False),
    )

    runtime = _make_runtime()
    runtime._ppk2 = _FakePpk2()
    runtime._ppk2_sessions["active"] = _CaptureSession(
        session_id="active",
        capture_type="ppk2_current",
        capture_seconds=1.0,
        backend=_FakeBackend(),
    )

    with pytest.raises(RuntimeError):
        runtime.disconnect(targets=["ppk2"], force=False)


def test_disconnect_force_stops_sessions_and_disconnects(monkeypatch) -> None:
    monkeypatch.setattr(
        "benchd_service.capabilities.HaloAutomatedBench.detect",
        lambda **_kwargs: _FakeDetection(esp32=True, ppk2=True, saleae=True),
    )

    runtime = _make_runtime()
    ppk2 = _FakePpk2()
    backend = _FakeBackend()
    runtime._ppk2 = ppk2
    runtime._ppk2_sessions["active"] = _CaptureSession(
        session_id="active",
        capture_type="ppk2_current",
        capture_seconds=1.0,
        backend=backend,
    )

    payload = runtime.disconnect(targets=["ppk2"], force=True)

    assert payload["ok"] is True
    assert payload["captures_stopped"]["ppk2"] == 1
    assert payload["disconnected"]["ppk2"] is True
    assert backend.stopped is True
    assert ppk2.closed is True
