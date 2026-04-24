from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hardware_tools.benches.halo_board_workbench.automated_bench import HaloAutomatedBench
from hardware_tools.benches.halo_board_workbench.device import HaloBoardWorkbench, WorkbenchProfile, load_profile

from .capture_backends import Ppk2CurrentCaptureBackend, SaleaeLogic2CaptureBackend
from .events import EventBus


@dataclass(slots=True)
class _CaptureSession:
    session_id: str
    capture_type: str
    capture_seconds: float
    backend: Any


def default_profile_path() -> Path:
    return Path(__file__).resolve().parent / "profiles" / "syc_00048_r00_dvt2_tp_carrier.json"


class BenchCapabilityRuntime:
    """Instrument runtime with auto-detection and action dispatch."""

    def __init__(
        self,
        *,
        profile_path: Path | None,
        esp32_port: str | None,
        ppk2_port: str | None,
        saleae_host: str,
        saleae_port: int,
        event_bus: EventBus,
        default_output_dir: Path,
    ) -> None:
        self._profile = load_profile((profile_path or default_profile_path()).resolve())
        self._esp32_port_override = esp32_port
        self._ppk2_port_override = ppk2_port
        self._saleae_host = str(saleae_host)
        self._saleae_port = int(saleae_port)
        self._event_bus = event_bus
        self._default_output_dir = default_output_dir.resolve()

        self._lock = threading.RLock()
        self._detection_cache: dict[str, Any] | None = None

        self._workbench: HaloBoardWorkbench | None = None
        self._ppk2: Any | None = None

        self._saleae_sessions: dict[str, _CaptureSession] = {}
        self._ppk2_sessions: dict[str, _CaptureSession] = {}

    @property
    def profile(self) -> WorkbenchProfile:
        return self._profile

    def close(self) -> None:
        with self._lock:
            for session in list(self._ppk2_sessions.values()):
                try:
                    session.backend.stop()
                except Exception:
                    pass
            self._ppk2_sessions.clear()

            for session in list(self._saleae_sessions.values()):
                try:
                    session.backend.stop()
                except Exception:
                    pass
            self._saleae_sessions.clear()

            if self._ppk2 is not None:
                try:
                    self._ppk2.close()
                except Exception:
                    pass
                self._ppk2 = None

            if self._workbench is not None:
                try:
                    self._workbench.close()
                except Exception:
                    pass
                self._workbench = None

    def _detect(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if self._detection_cache is not None and not force_refresh:
            return self._detection_cache

        detection = HaloAutomatedBench.detect(
            esp32_port=self._esp32_port_override,
            ppk2_port=self._ppk2_port_override,
            saleae_host=self._saleae_host,
            saleae_port=self._saleae_port,
        )
        payload = detection.to_dict()
        capabilities = {
            "uut.reset": bool(detection.esp32_available),
            "uut.button_press": bool(detection.esp32_available),
            "uut.gpio_set": bool(detection.esp32_available),
            "power.source_set": bool(detection.ppk2_available),
            "capture.saleae.start": bool(detection.saleae_available),
            "capture.saleae.stop": bool(detection.saleae_available),
            "capture.saleae.export": bool(detection.saleae_available),
            "capture.ppk2.start": bool(detection.ppk2_available),
            "capture.ppk2.stop": bool(detection.ppk2_available),
            "capture.ppk2.export": bool(detection.ppk2_available),
        }

        result = {
            "detection": payload,
            "capabilities": capabilities,
            "selected": {
                "esp32_port": payload.get("selected_esp32_port"),
                "ppk2_port": payload.get("selected_ppk2_port"),
                "saleae_host": self._saleae_host,
                "saleae_port": self._saleae_port,
            },
            "profile": {
                "profile_id": self._profile.profile_id,
                "board": self._profile.board,
                "carrier": self._profile.carrier,
            },
        }
        self._detection_cache = result
        return result

    def get_instruments(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            data = self._detect(force_refresh=refresh)
            self._event_bus.publish("instruments.snapshot", data)
            return data

    def _ensure_workbench(self) -> HaloBoardWorkbench:
        if self._workbench is not None:
            return self._workbench

        detection = self._detect(force_refresh=True)
        esp32_port = self._esp32_port_override or str(detection["selected"].get("esp32_port") or "").strip() or None
        if esp32_port is None:
            raise RuntimeError("No ESP32 bridge detected for bench GPIO/UART operations")

        workbench = HaloBoardWorkbench.from_serial_port(
            profile=self._profile,
            port=esp32_port,
            auto_port=False,
        )
        workbench.connect()
        self._workbench = workbench
        self._event_bus.publish("instrument.connected", {"instrument": "esp32_bridge", "port": esp32_port})
        return workbench

    def _ensure_ppk2(self) -> Any:
        if self._ppk2 is not None:
            return self._ppk2

        detection = self._detect(force_refresh=True)
        ppk2_port = self._ppk2_port_override or str(detection["selected"].get("ppk2_port") or "").strip() or None
        if ppk2_port is None:
            raise RuntimeError("No PPK2 detected for power/capture operations")

        from hardware_tools.interfaces.ppk2 import PowerProfilerKit2

        device = PowerProfilerKit2(port=ppk2_port)
        device.get_metadata()
        self._ppk2 = device
        self._event_bus.publish("instrument.connected", {"instrument": "ppk2", "port": ppk2_port})
        return device

    def _resolve_gpio(self, payload: dict[str, Any]) -> int:
        if payload.get("gpio") is not None:
            return int(payload["gpio"])

        signal = str(payload.get("signal") or "").strip()
        if not signal:
            raise ValueError("either 'gpio' or 'signal' is required")

        entry = self._profile.signal(signal)
        if entry.esp32_gpio is None:
            raise RuntimeError(f"signal '{signal}' has no ESP32 GPIO mapping")
        return int(entry.esp32_gpio)

    def invoke_action(self, action: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        body = payload or {}
        with self._lock:
            self._event_bus.publish("action.started", {"action": action, "payload": body})
            if action == "uut.reset":
                result = self._ensure_workbench().reset(duration_ms=int(body.get("duration_ms", 120)))
                response = {"ok": True, "action": action, "result": result}
            elif action == "uut.button_press":
                result = self._ensure_workbench().press_button(duration_ms=int(body.get("duration_ms", 120)))
                response = {"ok": True, "action": action, "result": result}
            elif action == "uut.gpio_set":
                gpio = self._resolve_gpio(body)
                value = int(body.get("value", 0))
                result = self._ensure_workbench().gp(gpio).set(value)
                response = {"ok": True, "action": action, "gpio": gpio, "value": value, "result": result}
            elif action == "power.source_set":
                from hardware_tools.interfaces.ppk2 import PowerMode

                ppk2 = self._ensure_ppk2()
                voltage_mv = body.get("voltage_mv")
                if voltage_mv is not None:
                    ppk2.set_power_mode(PowerMode.SOURCE)
                    ppk2.set_source_voltage(int(voltage_mv))
                enabled = bool(body.get("on", True))
                ppk2.set_dut_power(enabled)
                response = {
                    "ok": True,
                    "action": action,
                    "on": enabled,
                    "voltage_mv": int(voltage_mv) if voltage_mv is not None else None,
                }
            elif action == "capture.saleae.start":
                session_id = str(body.get("session_id") or "default")
                if session_id in self._saleae_sessions:
                    raise RuntimeError(f"saleae capture session '{session_id}' already active")

                capture_seconds = float(body.get("capture_seconds", 5.0))
                backend = SaleaeLogic2CaptureBackend(
                    {
                        "host": body.get("host", self._saleae_host),
                        "port": int(body.get("port", self._saleae_port)),
                        "auto_start_application": bool(body.get("auto_start_application", True)),
                        "startup_timeout_s": float(body.get("startup_timeout_s", 20.0)),
                        "analog_channels": dict(body.get("analog_channels", {})),
                        "digital_channels": list(body.get("digital_channels", [])),
                        "sample_rate_hz": int(body.get("sample_rate_hz", 1_000_000)),
                        "export_csv": bool(body.get("export_csv", True)),
                    }
                )
                backend.prepare()
                backend.start(total_duration_s=capture_seconds)
                self._saleae_sessions[session_id] = _CaptureSession(
                    session_id=session_id,
                    capture_type="saleae_logic2",
                    capture_seconds=capture_seconds,
                    backend=backend,
                )
                response = {"ok": True, "action": action, "session_id": session_id, "capture_seconds": capture_seconds}
            elif action == "capture.saleae.stop":
                session_id = str(body.get("session_id") or "default")
                session = self._saleae_sessions.get(session_id)
                if session is None:
                    raise KeyError(f"saleae capture session '{session_id}' not found")
                session.backend.stop()
                response = {"ok": True, "action": action, "session_id": session_id}
            elif action == "capture.saleae.export":
                session_id = str(body.get("session_id") or "default")
                session = self._saleae_sessions.get(session_id)
                if session is None:
                    raise KeyError(f"saleae capture session '{session_id}' not found")
                output_dir = Path(str(body.get("output_dir") or self._default_output_dir / "captures")).resolve()
                files, metrics = session.backend.export(output_dir=output_dir)
                if bool(body.get("close_session", True)):
                    self._saleae_sessions.pop(session_id, None)
                response = {
                    "ok": True,
                    "action": action,
                    "session_id": session_id,
                    "files": files,
                    "metrics": metrics,
                }
            elif action == "capture.ppk2.start":
                session_id = str(body.get("session_id") or "default")
                if session_id in self._ppk2_sessions:
                    raise RuntimeError(f"ppk2 capture session '{session_id}' already active")

                capture_seconds = float(body.get("capture_seconds", 5.0))
                detection = self._detect(force_refresh=True)
                default_ppk_port = (
                    self._ppk2_port_override
                    or str(detection["selected"].get("ppk2_port") or "").strip()
                    or None
                )
                backend = Ppk2CurrentCaptureBackend(
                    {
                        "port": body.get("port", default_ppk_port),
                        "source_mode": bool(body.get("source_mode", True)),
                        "source_voltage_mv": body.get("source_voltage_mv"),
                        "dut_power_on": bool(body.get("dut_power_on", True)),
                        "power_off_on_stop": bool(body.get("power_off_on_stop", True)),
                    }
                )
                backend.prepare()
                backend.start(total_duration_s=capture_seconds)
                self._ppk2_sessions[session_id] = _CaptureSession(
                    session_id=session_id,
                    capture_type="ppk2_current",
                    capture_seconds=capture_seconds,
                    backend=backend,
                )
                response = {"ok": True, "action": action, "session_id": session_id, "capture_seconds": capture_seconds}
            elif action == "capture.ppk2.stop":
                session_id = str(body.get("session_id") or "default")
                session = self._ppk2_sessions.get(session_id)
                if session is None:
                    raise KeyError(f"ppk2 capture session '{session_id}' not found")
                session.backend.stop()
                response = {"ok": True, "action": action, "session_id": session_id}
            elif action == "capture.ppk2.export":
                session_id = str(body.get("session_id") or "default")
                session = self._ppk2_sessions.get(session_id)
                if session is None:
                    raise KeyError(f"ppk2 capture session '{session_id}' not found")
                output_dir = Path(str(body.get("output_dir") or self._default_output_dir / "captures")).resolve()
                files, metrics = session.backend.export(output_dir=output_dir)
                if bool(body.get("close_session", True)):
                    self._ppk2_sessions.pop(session_id, None)
                response = {
                    "ok": True,
                    "action": action,
                    "session_id": session_id,
                    "files": files,
                    "metrics": metrics,
                }
            else:
                raise KeyError(f"unsupported action '{action}'")

            self._event_bus.publish("action.completed", response)
            return response
