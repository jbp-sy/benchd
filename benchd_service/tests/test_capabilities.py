from __future__ import annotations

from pathlib import Path

from benchd_service.capabilities import BenchCapabilityRuntime, default_profile_path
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


def test_capability_matrix(monkeypatch) -> None:
    monkeypatch.setattr(
        "benchd_service.capabilities.HaloAutomatedBench.detect",
        lambda **_kwargs: _FakeDetection(esp32=True, ppk2=False, saleae=True),
    )

    runtime = BenchCapabilityRuntime(
        profile_path=default_profile_path(),
        esp32_port=None,
        ppk2_port=None,
        saleae_host="127.0.0.1",
        saleae_port=10430,
        event_bus=EventBus(),
        default_output_dir=Path("/tmp/benchd-tests"),
    )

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

    runtime = BenchCapabilityRuntime(
        profile_path=default_profile_path(),
        esp32_port=None,
        ppk2_port=None,
        saleae_host="127.0.0.1",
        saleae_port=10430,
        event_bus=EventBus(),
        default_output_dir=Path("/tmp/benchd-tests"),
    )

    runtime.get_instruments(refresh=False)
    runtime.get_instruments(refresh=False)
    runtime.get_instruments(refresh=True)

    assert calls["count"] == 2
