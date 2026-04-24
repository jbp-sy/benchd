from __future__ import annotations

import csv
import inspect
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hardware_tools.saleae_runtime import (
    connect_saleae_manager,
    make_timed_capture_mode,
    negotiate_analog_sample_rate,
)


class CaptureBackend:
    capture_type: str

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def prepare(self) -> None:
        raise NotImplementedError

    def start(self, *, total_duration_s: float) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def export(self, *, output_dir: Path) -> tuple[dict[str, str], dict[str, Any]]:
        raise NotImplementedError


@dataclass(slots=True)
class _JoulescopeSample:
    timestamp_unix_s: float
    elapsed_s: float
    current_ma: float
    voltage_v: float
    power_w: float
    charge_c: float
    energy_j: float


class SaleaeLogic2CaptureBackend(CaptureBackend):
    capture_type = "saleae_logic2"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self._manager: Any | None = None
        self._capture: Any | None = None
        self._auto_started = False
        self._launch_command: str | None = None
        self._sample_rate_requested_hz: int | None = None
        self._sample_rate_applied_hz: int | None = None

    def prepare(self) -> None:
        host = str(self.config.get("host", "127.0.0.1"))
        port = int(self.config.get("port", 10430))
        conn = connect_saleae_manager(
            host=host,
            port=port,
            auto_start_application=bool(self.config.get("auto_start_application", True)),
            startup_timeout_s=float(self.config.get("startup_timeout_s", 20.0)),
        )
        self._auto_started = bool(conn.auto_started)
        self._launch_command = conn.launch_command
        manager = conn.manager
        try:
            manager.close()
        except Exception:
            pass

    def start(self, *, total_duration_s: float) -> None:
        from saleae import automation  # type: ignore

        host = str(self.config.get("host", "127.0.0.1"))
        port = int(self.config.get("port", 10430))
        analog_channels = [int(ch) for ch in dict(self.config.get("analog_channels", {})).values()]
        digital_channels = [int(ch) for ch in list(self.config.get("digital_channels", []))]
        sample_rate_hz = int(self.config.get("sample_rate_hz", 1_000_000))
        self._sample_rate_requested_hz = sample_rate_hz
        self._sample_rate_applied_hz = sample_rate_hz

        conn = connect_saleae_manager(
            host=host,
            port=port,
            auto_start_application=bool(self.config.get("auto_start_application", True)),
            startup_timeout_s=float(self.config.get("startup_timeout_s", 20.0)),
        )
        self._auto_started = bool(conn.auto_started)
        self._launch_command = conn.launch_command
        self._manager = conn.manager
        def _start_with_rate(analog_rate_hz: int) -> Any:
            device_config = automation.LogicDeviceConfiguration(
                enabled_digital_channels=digital_channels,
                enabled_analog_channels=analog_channels,
                analog_sample_rate=analog_rate_hz,
            )
            capture_config = automation.CaptureConfiguration(
                capture_mode=make_timed_capture_mode(
                    automation,
                    duration_seconds=float(total_duration_s),
                )
            )
            return self._manager.start_capture(
                device_configuration=device_config,
                capture_configuration=capture_config,
            )

        try:
            self._capture = _start_with_rate(sample_rate_hz)
        except Exception as exc:
            negotiated_rate = (
                negotiate_analog_sample_rate(requested_hz=sample_rate_hz, error=exc)
                if analog_channels
                else None
            )
            if negotiated_rate is None or negotiated_rate == sample_rate_hz:
                raise
            self._sample_rate_applied_hz = int(negotiated_rate)
            self._capture = _start_with_rate(int(negotiated_rate))

    def stop(self) -> None:
        return

    def export(self, *, output_dir: Path) -> tuple[dict[str, str], dict[str, Any]]:
        if self._capture is None:
            return {}, {}

        output_dir.mkdir(parents=True, exist_ok=True)
        capture_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        raw_capture_path = output_dir / f"saleae_capture_{capture_id}.sal"
        csv_path = output_dir / f"saleae_capture_{capture_id}.csv"
        csv_default_used = False

        self._capture.wait()
        self._capture.save_capture(str(raw_capture_path))
        if bool(self.config.get("export_csv", True)):
            export_fn = self._capture.export_raw_data_csv
            try:
                signature = inspect.signature(export_fn)
                if "filename" in signature.parameters:
                    export_fn(directory=str(output_dir), filename=csv_path.name)
                else:
                    export_fn(directory=str(output_dir))
            except TypeError:
                export_fn(directory=str(output_dir))
            if not csv_path.exists():
                default_csv = output_dir / "analog.csv"
                if default_csv.exists():
                    csv_path = default_csv
                    csv_default_used = True

        files = {"raw_capture": str(raw_capture_path)}
        if bool(self.config.get("export_csv", True)):
            files["csv"] = str(csv_path)

        metrics = {
            "capture_id": capture_id,
            "channels": dict(self.config.get("analog_channels", {})),
            "logic2_auto_started": self._auto_started,
            "sample_rate_requested_hz": self._sample_rate_requested_hz,
            "sample_rate_applied_hz": self._sample_rate_applied_hz,
            "sample_rate_auto_adjusted": (
                self._sample_rate_requested_hz is not None
                and self._sample_rate_applied_hz is not None
                and self._sample_rate_requested_hz != self._sample_rate_applied_hz
            ),
            "csv_default_name_used": csv_default_used,
        }
        if self._launch_command:
            metrics["logic2_launch_command"] = self._launch_command

        if self._manager is not None:
            try:
                self._manager.close()
            except Exception:
                pass

        return files, metrics


class JoulescopeStatsCaptureBackend(CaptureBackend):
    capture_type = "joulescope_stats"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self._driver: Any | None = None
        self._device = ""
        self._topic = ""
        self._callback: Any | None = None
        self._started_s = 0.0
        self._samples_lock = threading.Lock()
        self._samples: list[_JoulescopeSample] = []

    @staticmethod
    def _normalize_device(value: str) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        if text.startswith("/js"):
            return text
        parts = [part for part in text.split("/") if part]
        if len(parts) >= 2 and parts[0].startswith("js"):
            return f"/{parts[0]}/{parts[1]}"
        return ""

    def prepare(self) -> None:
        try:
            from pyjoulescope_driver import Driver
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(f"Joulescope support unavailable: {exc}") from exc

        driver = Driver()
        driver.__enter__()
        try:
            devices = list(driver.device_paths())
            if not devices:
                raise RuntimeError("No Joulescope devices detected")
        finally:
            driver.__exit__(None, None, None)

    def _on_stats(self, _topic: str, value: dict[str, Any]) -> None:
        try:
            signals = value.get("signals", {})
            accumulators = value.get("accumulators", {})
            current_ma = float(signals.get("current", {}).get("avg", {}).get("value", 0.0)) * 1000.0
            voltage_v = float(signals.get("voltage", {}).get("avg", {}).get("value", 0.0))
            power_w = float(signals.get("power", {}).get("avg", {}).get("value", 0.0))
            charge_c = float(accumulators.get("charge", {}).get("value", 0.0))
            energy_j = float(accumulators.get("energy", {}).get("value", 0.0))
        except Exception:
            return

        elapsed_s = 0.0
        if self._started_s > 0:
            elapsed_s = time.monotonic() - self._started_s

        row = _JoulescopeSample(
            timestamp_unix_s=time.time(),
            elapsed_s=elapsed_s,
            current_ma=current_ma,
            voltage_v=voltage_v,
            power_w=power_w,
            charge_c=charge_c,
            energy_j=energy_j,
        )
        with self._samples_lock:
            self._samples.append(row)

    def start(self, *, total_duration_s: float) -> None:
        try:
            from pyjoulescope_driver import Driver
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(f"Joulescope support unavailable: {exc}") from exc

        selected = self._normalize_device(str(self.config.get("device", "")))
        driver = Driver()
        driver.__enter__()

        raw_devices = list(driver.device_paths())
        devices: dict[str, str] = {}
        for raw_path in raw_devices:
            canonical = self._normalize_device(str(raw_path))
            if canonical:
                devices[canonical] = str(raw_path)
        if not devices:
            driver.__exit__(None, None, None)
            raise RuntimeError("No Joulescope devices detected")

        canonical_device = selected if selected in devices else next(iter(devices.keys()))
        device = devices[canonical_device]
        driver.open(device)

        frequency_hz = float(self.config.get("sample_frequency_hz", 20.0))
        scnt = int(round((2_000_000 if "js110" in device else 1_000_000) / frequency_hz))

        if "js110" in device:
            driver.publish(f"{device}/s/i/range/select", "auto")
            driver.publish(f"{device}/s/i/ctrl", "on")
            driver.publish(f"{device}/s/v/ctrl", "on")
            driver.publish(f"{device}/s/p/ctrl", "on")
            driver.publish(f"{device}/s/stats/scnt", scnt)
            driver.publish(f"{device}/s/stats/ctrl", "on")
        else:
            driver.publish(f"{device}/s/i/range/mode", "auto")
            driver.publish(f"{device}/s/stats/scnt", scnt)
            driver.publish(f"{device}/s/stats/ctrl", 1)

        self._driver = driver
        self._device = device
        self._topic = f"{device}/s/stats/value"
        self._callback = self._on_stats
        self._started_s = time.monotonic()
        with self._samples_lock:
            self._samples.clear()
        driver.subscribe(self._topic, "pub", self._callback)

    def stop(self) -> None:
        if self._driver is None:
            return

        if self._topic and self._callback is not None:
            try:
                self._driver.unsubscribe(self._topic, self._callback)
            except Exception:
                pass
        if self._device:
            try:
                self._driver.publish(f"{self._device}/s/stats/ctrl", 0)
            except Exception:
                pass

    def export(self, *, output_dir: Path) -> tuple[dict[str, str], dict[str, Any]]:
        output_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        csv_path = output_dir / f"joulescope_isys_{ts}.csv"

        with self._samples_lock:
            samples = list(self._samples)

        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "timestamp_unix_s",
                    "elapsed_s",
                    "isys_current_ma",
                    "isys_current_ua",
                    "voltage_v",
                    "power_w",
                    "charge_c",
                    "energy_j",
                ],
            )
            writer.writeheader()
            for sample in samples:
                writer.writerow(
                    {
                        "timestamp_unix_s": f"{sample.timestamp_unix_s:.6f}",
                        "elapsed_s": f"{sample.elapsed_s:.6f}",
                        "isys_current_ma": f"{sample.current_ma:.6f}",
                        "isys_current_ua": f"{sample.current_ma * 1000.0:.6f}",
                        "voltage_v": f"{sample.voltage_v:.6f}",
                        "power_w": f"{sample.power_w:.9f}",
                        "charge_c": f"{sample.charge_c:.9f}",
                        "energy_j": f"{sample.energy_j:.9f}",
                    }
                )

        if self._driver is not None:
            try:
                if self._device:
                    self._driver.close(self._device)
            except Exception:
                pass
            try:
                self._driver.__exit__(None, None, None)
            except Exception:
                pass

        return {"csv": str(csv_path)}, {"sample_count": len(samples)}


class Ppk2CurrentCaptureBackend(CaptureBackend):
    capture_type = "ppk2_current"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self._device: Any | None = None
        self._capture_thread: threading.Thread | None = None
        self._samples: list[Any] = []
        self._capture_error: str | None = None
        self._duration_s = 0.0
        self._metadata: Any | None = None
        self._selected_port: str | None = None

    def _connect_device(self) -> tuple[Any, Any]:
        try:
            from hardware_tools.interfaces.ppk2 import PowerProfilerKit2
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(f"PPK2 support unavailable: {exc}") from exc

        configured_port = str(self.config.get("port") or "").strip() or None
        excluded_ports = {
            str(port).strip()
            for port in list(self.config.get("exclude_ports", []))
            if str(port).strip()
        }
        errors: list[str] = []
        attempted: set[str] = set()

        def _attempt(port: str | None) -> tuple[Any, Any]:
            label = port if port else "auto"
            if port:
                attempted.add(port)
            device = None
            try:
                device = PowerProfilerKit2(port=port)
                metadata = device.get_metadata()
                return device, metadata
            except Exception as exc:
                if device is not None:
                    try:
                        device.close()
                    except Exception:
                        pass
                errors.append(f"{label}: {exc}")
                raise

        first_exc: Exception | None = None
        try:
            if configured_port is not None:
                if configured_port in excluded_ports:
                    raise RuntimeError(f"configured port '{configured_port}' is reserved by another instrument")
                device, metadata = _attempt(configured_port)
                self._selected_port = configured_port
                return device, metadata
            if not excluded_ports:
                device, metadata = _attempt(None)
                self._selected_port = None
                return device, metadata
            raise RuntimeError("auto port selection disabled because excluded ports are present")
        except Exception as exc:
            first_exc = exc
            if configured_port is not None:
                raise RuntimeError(f"PPK2 open failed for configured port '{configured_port}': {first_exc}") from first_exc

            candidates: list[str] = []
            try:
                candidates = [str(device.path).strip() for device in PowerProfilerKit2.list_devices() if str(device.path).strip()]
            except Exception as exc:
                errors.append(f"list_devices: {exc}")

            for candidate in candidates:
                if candidate in attempted or candidate in excluded_ports:
                    continue
                try:
                    device, metadata = _attempt(candidate)
                    self._selected_port = candidate
                    return device, metadata
                except Exception:
                    continue

            excluded_msg = f"; excluded: {sorted(excluded_ports)}" if excluded_ports else ""
            raise RuntimeError(f"PPK2 open failed for all detected candidates: {'; '.join(errors)}{excluded_msg}") from first_exc

    def prepare(self) -> None:
        if self._device is None:
            self._device, self._metadata = self._connect_device()
        else:
            self._metadata = self._device.get_metadata()

    def _capture_worker(self) -> None:
        try:
            self._samples = self._device.capture(duration_s=self._duration_s) if self._device is not None else []
        except Exception as exc:  # pragma: no cover
            self._capture_error = str(exc)

    def start(self, *, total_duration_s: float) -> None:
        try:
            from hardware_tools.interfaces.ppk2 import PowerMode
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(f"PPK2 support unavailable: {exc}") from exc

        self._duration_s = float(total_duration_s)
        if self._device is None:
            self._device, self._metadata = self._connect_device()
        else:
            self._metadata = self._device.get_metadata()

        if bool(self.config.get("source_mode", True)):
            self._device.set_power_mode(PowerMode.SOURCE)
        if self.config.get("source_voltage_mv") is not None:
            self._device.set_source_voltage(int(self.config["source_voltage_mv"]))
        if bool(self.config.get("dut_power_on", True)):
            self._device.set_dut_power(True)

        self._device.start_measuring()
        self._capture_error = None
        self._samples = []
        self._capture_thread = threading.Thread(target=self._capture_worker, daemon=True)
        self._capture_thread.start()

    def stop(self) -> None:
        if self._device is None:
            return

        if self._capture_thread is not None:
            self._capture_thread.join(timeout=max(self._duration_s + 5.0, 5.0))
        try:
            self._device.stop_measuring()
        except Exception:
            pass

        if bool(self.config.get("power_off_on_stop", True)):
            try:
                self._device.set_dut_power(False)
            except Exception:
                pass

        if self._capture_error:
            raise RuntimeError(f"PPK2 capture failed: {self._capture_error}")

    def set_voltage_mv(self, value_mv: int) -> None:
        if self._device is None:
            raise RuntimeError("PPK2 backend is not active")
        self._device.set_source_voltage(int(value_mv))

    def set_output_enabled(self, enabled: bool) -> None:
        if self._device is None:
            raise RuntimeError("PPK2 backend is not active")
        self._device.set_dut_power(bool(enabled))

    def export(self, *, output_dir: Path) -> tuple[dict[str, str], dict[str, Any]]:
        output_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        csv_path = output_dir / f"ppk2_current_{ts}.csv"

        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=["index", "timestamp_us", "current_ua", "logic_bits", "counter", "missing_before"],
            )
            writer.writeheader()
            for sample in self._samples:
                writer.writerow(
                    {
                        "index": getattr(sample, "index", 0),
                        "timestamp_us": getattr(sample, "timestamp_us", 0),
                        "current_ua": getattr(sample, "current_ua", 0),
                        "logic_bits": getattr(sample, "logic_bits", 0),
                        "counter": getattr(sample, "counter", 0),
                        "missing_before": getattr(sample, "missing_before", 0),
                    }
                )

        summary_metrics: dict[str, Any] = {"sample_count": len(self._samples)}
        if self._device is not None:
            try:
                summary = self._device.summarize(self._samples)
                summary_metrics.update(
                    {
                        "duration_s": getattr(summary, "duration_s", None),
                        "mean_current_ua": getattr(summary, "mean_current_ua", None),
                        "peak_current_ua": getattr(summary, "peak_current_ua", None),
                        "min_current_ua": getattr(summary, "min_current_ua", None),
                        "lost_samples": getattr(summary, "lost_samples", None),
                    }
                )
            except Exception:
                pass
            try:
                self._device.close()
            except Exception:
                pass

        return {"csv": str(csv_path)}, summary_metrics
