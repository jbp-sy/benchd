"""Higher-level Halo automated bench API with instrument detection and overrides."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from benchd_service.halo_board_workbench.device import HaloBoardWorkbench, WorkbenchProfile, load_profile
from benchd_service.saleae_runtime import connect_saleae_manager


@dataclass(slots=True, frozen=True)
class BenchDetection:
    esp32_available: bool
    gpio_interface_available: bool
    ppk2_available: bool
    saleae_available: bool
    saleae_usb_present: bool
    swd_interface_available: bool
    swd_tooling_available: bool
    stlink_probe_available: bool
    esp32_candidates: tuple[str, ...]
    ppk2_candidates: tuple[str, ...]
    saleae_usb_candidates: tuple[str, ...]
    stlink_probe_serials: tuple[str, ...]
    swd_tools_found: tuple[str, ...]
    selected_esp32_port: str | None
    selected_ppk2_port: str | None
    saleae_host: str
    saleae_port: int
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class HaloAutomatedBench:
    """Composed bench abstraction for GPIO/UART (ESP32), VBAT power (PPK2), and trace probe checks (Saleae)."""

    def __init__(
        self,
        *,
        profile: WorkbenchProfile,
        esp32_port: str | None = None,
        ppk2_port: str | None = None,
        saleae_host: str = "127.0.0.1",
        saleae_port: int = 10430,
    ) -> None:
        self.profile = profile
        self.esp32_port = esp32_port
        self.ppk2_port = ppk2_port
        self.saleae_host = saleae_host
        self.saleae_port = int(saleae_port)

        self._workbench: HaloBoardWorkbench | None = None
        self._ppk2: Any | None = None

    @staticmethod
    def default_profile_path() -> Path:
        return Path(__file__).resolve().parents[1] / "profiles" / "syc_00048_r00_dvt2_tp_carrier.json"

    @classmethod
    def from_defaults(
        cls,
        *,
        profile_path: Path | None = None,
        esp32_port: str | None = None,
        ppk2_port: str | None = None,
        saleae_host: str = "127.0.0.1",
        saleae_port: int = 10430,
    ) -> "HaloAutomatedBench":
        profile = load_profile((profile_path or cls.default_profile_path()).resolve())
        return cls(
            profile=profile,
            esp32_port=esp32_port,
            ppk2_port=ppk2_port,
            saleae_host=saleae_host,
            saleae_port=saleae_port,
        )

    @classmethod
    def detect(
        cls,
        *,
        esp32_port: str | None = None,
        ppk2_port: str | None = None,
        saleae_host: str = "127.0.0.1",
        saleae_port: int = 10430,
    ) -> BenchDetection:
        notes: list[str] = []

        esp32_candidates: list[str] = []
        protocol_esp32_candidates: list[str] = []
        try:
            from benchd_service.interfaces.esp32_gpio.device import EspGpioBridge

            esp32_candidates = [candidate.device for candidate in EspGpioBridge.list_candidate_ports()]
            try:
                detected = EspGpioBridge.list_devices(probe=True)
                protocol_esp32_candidates = [
                    str(device.device)
                    for device in detected
                    if bool(getattr(device, "is_protocol_device", False)) and str(getattr(device, "device", "")).strip()
                ]
            except Exception as exc:
                notes.append(f"esp32 protocol probe list unavailable: {exc}")
        except Exception as exc:  # pragma: no cover
            notes.append(f"esp32 detection unavailable: {exc}")

        ppk2_candidates: list[str] = []
        try:
            from benchd_service.interfaces.ppk2 import PowerProfilerKit2

            ppk2_candidates = [device.path for device in PowerProfilerKit2.list_devices()]
        except Exception as exc:  # pragma: no cover
            notes.append(f"ppk2 detection unavailable: {exc}")

        saleae_available = False
        try:
            from saleae import automation  # type: ignore

            manager = automation.Manager.connect(address=saleae_host, port=int(saleae_port))
            try:
                manager.close()
            except Exception:
                pass
            saleae_available = True
        except Exception as exc:  # pragma: no cover
            notes.append(f"saleae unavailable on {saleae_host}:{saleae_port}: {exc}")

        saleae_usb_candidates: list[str] = []
        try:
            from serial.tools import list_ports

            for port in list_ports.comports():
                text = " ".join(
                    part
                    for part in [
                        str(getattr(port, "description", "") or ""),
                        str(getattr(port, "manufacturer", "") or ""),
                        str(getattr(port, "product", "") or ""),
                        str(getattr(port, "hwid", "") or ""),
                    ]
                    if part
                ).lower()
                if "saleae" in text or "logic" in text:
                    saleae_usb_candidates.append(port.device)
        except Exception as exc:  # pragma: no cover
            notes.append(f"saleae usb probe unavailable: {exc}")

        swd_tools_found: list[str] = []
        for tool_name in ("pyocd", "JLinkExe", "STM32_Programmer_CLI"):
            if shutil.which(tool_name):
                swd_tools_found.append(tool_name)
        if not swd_tools_found:
            notes.append("no SWD tool executables found on PATH (pyocd, JLinkExe, STM32_Programmer_CLI)")

        stlink_probe_serials: list[str] = []

        selected_esp32 = esp32_port if esp32_port else (
            protocol_esp32_candidates[0]
            if protocol_esp32_candidates
            else (esp32_candidates[0] if esp32_candidates else None)
        )
        selected_ppk2 = ppk2_port if ppk2_port else (ppk2_candidates[0] if ppk2_candidates else None)
        esp32_probe_ok = False
        if selected_esp32 is not None and selected_esp32 in protocol_esp32_candidates:
            esp32_probe_ok = True
        elif selected_esp32 is not None:
            try:
                from benchd_service.interfaces.esp32_gpio.device import EspGpioBridge, SerialConfig

                bridge = EspGpioBridge(
                    SerialConfig(
                        port=selected_esp32,
                        auto_port=False,
                        timeout=0.6,
                        boot_wait_s=0.2,
                        reconnect_retries=0,
                    )
                )
                try:
                    response = bridge.request({"cmd": "ping"})
                    protocol = ""
                    if isinstance(response, dict):
                        protocol = str(response.get("meta", {}).get("protocol", ""))
                    if protocol == "esp32-gpio-jsonl" or (
                        isinstance(response, dict) and str(response.get("cmd", "")).strip().lower() == "ping"
                    ):
                        esp32_probe_ok = True
                    else:
                        notes.append(
                            f"esp32 probe on {selected_esp32} returned unexpected response shape (missing bridge protocol)"
                        )
                finally:
                    try:
                        bridge.close()
                    except Exception:
                        pass
            except Exception as exc:
                notes.append(f"esp32 probe on {selected_esp32} failed: {exc}")
        gpio_interface_available = selected_esp32 is not None and esp32_probe_ok
        saleae_usb_present = bool(saleae_usb_candidates)
        if saleae_usb_present and not saleae_available:
            notes.append(
                "Saleae USB device detected but Logic2 automation endpoint is unreachable. "
                "Open Logic2 and enable Automation Server."
            )
        swd_tooling_available = bool(swd_tools_found)
        stlink_probe_available = bool(stlink_probe_serials)
        swd_interface_available = swd_tooling_available or stlink_probe_available

        return BenchDetection(
            esp32_available=selected_esp32 is not None and esp32_probe_ok,
            gpio_interface_available=gpio_interface_available,
            ppk2_available=selected_ppk2 is not None,
            saleae_available=saleae_available,
            saleae_usb_present=saleae_usb_present,
            swd_interface_available=swd_interface_available,
            swd_tooling_available=swd_tooling_available,
            stlink_probe_available=stlink_probe_available,
            esp32_candidates=tuple(esp32_candidates),
            ppk2_candidates=tuple(ppk2_candidates),
            saleae_usb_candidates=tuple(saleae_usb_candidates),
            stlink_probe_serials=tuple(stlink_probe_serials),
            swd_tools_found=tuple(swd_tools_found),
            selected_esp32_port=selected_esp32,
            selected_ppk2_port=selected_ppk2,
            saleae_host=saleae_host,
            saleae_port=int(saleae_port),
            notes=tuple(notes),
        )

    def connect(self) -> None:
        detection = self.detect(
            esp32_port=self.esp32_port,
            ppk2_port=self.ppk2_port,
            saleae_host=self.saleae_host,
            saleae_port=self.saleae_port,
        )
        if not detection.esp32_available:
            raise RuntimeError("No ESP32 bridge port detected. Provide --esp32-port to override.")
        if not detection.ppk2_available:
            raise RuntimeError("No PPK2 port detected. Provide --ppk2-port to override.")

        self.esp32_port = detection.selected_esp32_port
        self.ppk2_port = detection.selected_ppk2_port

        self._workbench = HaloBoardWorkbench.from_serial_port(
            profile=self.profile,
            port=self.esp32_port,
            auto_port=False,
        )
        self._workbench.connect()

        from benchd_service.interfaces.ppk2 import PowerProfilerKit2

        self._ppk2 = PowerProfilerKit2(port=self.ppk2_port)
        self._ppk2.get_metadata()

    def close(self) -> None:
        if self._ppk2 is not None:
            try:
                self._ppk2.close()
            except Exception:
                pass
            self._ppk2 = None

        if self._workbench is not None:
            self._workbench.close()
            self._workbench = None

    @property
    def workbench(self) -> HaloBoardWorkbench:
        if self._workbench is None:
            raise RuntimeError("ESP32 workbench is not connected")
        return self._workbench

    @property
    def ppk2(self) -> Any:
        if self._ppk2 is None:
            raise RuntimeError("PPK2 is not connected")
        return self._ppk2

    def power_on(self, *, voltage_mv: int = 3000) -> dict[str, Any]:
        from benchd_service.interfaces.ppk2 import PowerMode

        self.ppk2.set_power_mode(PowerMode.SOURCE)
        self.ppk2.set_source_voltage(int(voltage_mv))
        self.ppk2.set_dut_power(True)
        return {"ok": True, "voltage_mv": int(voltage_mv), "output_enabled": True}

    def power_off(self) -> dict[str, Any]:
        self.ppk2.set_dut_power(False)
        return {"ok": True, "output_enabled": False}

    # alias for teams that use this terminology
    def pour_on(self, *, voltage_mv: int = 3000) -> dict[str, Any]:
        return self.power_on(voltage_mv=voltage_mv)

    def pour_off(self) -> dict[str, Any]:
        return self.power_off()

    def reset(self, *, duration_ms: int = 120) -> dict[str, Any]:
        return self.workbench.reset(duration_ms=duration_ms)

    def press_button(self, *, duration_ms: int = 120) -> dict[str, Any]:
        return self.workbench.press_button(duration_ms=duration_ms)

    def enter_test_mode(self, *, enabled: bool = True) -> dict[str, Any]:
        return self.workbench.enter_test_mode(enabled=enabled)

    def uart_send(self, text: str, *, append_newline: bool = True) -> dict[str, Any]:
        return self.workbench.uart_send(text=text, append_newline=append_newline)

    def uart_read(self, *, max_bytes: int = 256, timeout_ms: int = 100) -> dict[str, Any]:
        return self.workbench.uart_read(max_bytes=max_bytes, timeout_ms=timeout_ms)

    def info(self) -> dict[str, Any]:
        detection = self.detect(
            esp32_port=self.esp32_port,
            ppk2_port=self.ppk2_port,
            saleae_host=self.saleae_host,
            saleae_port=self.saleae_port,
        )
        return {
            "profile_id": self.profile.profile_id,
            "detection": detection.to_dict(),
            "selected": {
                "esp32_port": self.esp32_port,
                "ppk2_port": self.ppk2_port,
                "saleae": f"{self.saleae_host}:{self.saleae_port}",
            },
        }

    @classmethod
    def ensure_saleae_rpc(
        cls,
        *,
        saleae_host: str = "127.0.0.1",
        saleae_port: int = 10430,
        startup_timeout_s: float = 20.0,
    ) -> dict[str, Any]:
        conn = connect_saleae_manager(
            host=saleae_host,
            port=int(saleae_port),
            auto_start_application=True,
            startup_timeout_s=startup_timeout_s,
        )
        try:
            conn.manager.close()
        except Exception:
            pass
        return {
            "ok": True,
            "saleae_host": saleae_host,
            "saleae_port": int(saleae_port),
            "auto_started": bool(conn.auto_started),
            "launch_command": conn.launch_command,
        }


def print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))
