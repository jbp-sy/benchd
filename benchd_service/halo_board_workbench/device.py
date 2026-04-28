"""High-level Halo bench abstraction using esp32-mcp-io-extender bridge APIs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from benchd_service.interfaces.esp32_gpio.device import EspGpioBridge, SerialConfig


@dataclass(slots=True, frozen=True)
class MappingEntry:
    signal: str
    carrier_header: str
    carrier_pin: int
    net: str
    owner: str
    direction: str
    esp32_gpio: int | None = None
    notes: str = ""


@dataclass(slots=True, frozen=True)
class WorkbenchProfile:
    profile_id: str
    board: str
    carrier: str
    mapping: tuple[MappingEntry, ...]
    capture_defaults: dict[str, Any]

    def signal(self, name: str) -> MappingEntry:
        key = name.strip().lower()
        for item in self.mapping:
            if item.signal.lower() == key:
                return item
        raise KeyError(f"unknown signal: {name}")


def load_profile(path: Path) -> WorkbenchProfile:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return WorkbenchProfile(
        profile_id=str(raw["profile_id"]),
        board=str(raw["board"]),
        carrier=str(raw["carrier"]),
        mapping=tuple(MappingEntry(**entry) for entry in raw["mapping"]),
        capture_defaults=dict(raw.get("capture_defaults", {})),
    )


class GpioPinHandle:
    def __init__(self, bridge: EspGpioBridge, gpio: int, call_fn):
        self.bridge = bridge
        self.gpio = gpio
        self._call = call_fn

    def set(self, value: int) -> dict[str, Any]:
        self._call("set_mode", pin=self.gpio, mode="output")
        return self._call("write", pin=self.gpio, value=1 if value else 0)

    def read(self) -> dict[str, Any]:
        self._call("set_mode", pin=self.gpio, mode="input")
        return self._call("read", pin=self.gpio)

    def pulse(self, duration_ms: int = 120, pulse_value: int = 1, restore: int = 0) -> dict[str, Any]:
        self._call("set_mode", pin=self.gpio, mode="output")
        return self._call(
            "digital_write_pulse",
            pin=self.gpio,
            value=1 if pulse_value else 0,
            duration_ms=duration_ms,
            restore=1 if restore else 0,
        )


class HaloBoardWorkbench:
    """Semantic and pin-level control over SYC-00048 mapped nets."""

    def __init__(self, bridge: EspGpioBridge, profile: WorkbenchProfile):
        self.bridge = bridge
        self.profile = profile

    @classmethod
    def from_serial_port(cls, *, profile: WorkbenchProfile, port: str | None = None, auto_port: bool = True) -> "HaloBoardWorkbench":
        bridge = EspGpioBridge(SerialConfig(port=port, auto_port=auto_port))
        return cls(bridge=bridge, profile=profile)

    def gp(self, gpio: int | str) -> GpioPinHandle:
        resolved = int(str(gpio).strip().replace("GP", ""))
        return GpioPinHandle(self.bridge, resolved, self._call_bridge)

    def _bridge_port(self) -> str | None:
        serial_config = getattr(self.bridge, "serial_config", None) or getattr(self.bridge, "config", None)
        port = getattr(serial_config, "port", None)
        if port:
            return str(port)
        return None

    def _assert_bridge_protocol(self) -> None:
        response = self.bridge.request({"cmd": "ping"})
        protocol = str(response.get("meta", {}).get("protocol", "")) if isinstance(response, dict) else ""
        if protocol == "esp32-gpio-jsonl":
            return
        if isinstance(response, dict) and str(response.get("cmd", "")).strip().lower() == "ping":
            # Older bridge firmware can reply to ping without meta.protocol.
            return
        if protocol != "esp32-gpio-jsonl":
            active = getattr(self.bridge, "active_port", None) or self._bridge_port() or "unknown"
            raise RuntimeError(
                f"unexpected bridge protocol on {active}: {protocol or 'unknown'} (expected esp32-gpio-jsonl)"
            )

    @staticmethod
    def _clone_serial_config_with_port(serial_config: Any, port: str, *, auto_port: bool) -> SerialConfig:
        source = serial_config or object()
        return SerialConfig(
            port=port,
            baudrate=int(getattr(source, "baudrate", 115200)),
            timeout=float(getattr(source, "timeout", 2.0)),
            boot_wait_s=float(getattr(source, "boot_wait_s", 0.8)),
            reconnect_retries=int(getattr(source, "reconnect_retries", 2)),
            reconnect_backoff_s=float(getattr(source, "reconnect_backoff_s", 0.25)),
            auto_port=bool(auto_port),
        )

    def _call_bridge(self, command: str, **kwargs: Any) -> dict[str, Any]:
        attempts = 2 if command in {"set_mode", "write", "digital_write_pulse", "read"} else 1
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                return self.bridge.call(command, **kwargs)
            except Exception as exc:
                last_exc = exc
                message = str(exc).lower()
                is_timeout = "timed out waiting for response" in message or "timeout" in message
                if not is_timeout or attempt >= attempts:
                    break
                # Try one quick retry for transient transport stalls.
                continue
        port = self._bridge_port()
        port_msg = f" on port={port}" if port else ""
        raise RuntimeError(
            f"ESP32 bridge command '{command}' failed{port_msg} after {attempts} attempt(s): {last_exc}"
        ) from last_exc

    def _signal_gpio(self, signal: str) -> int:
        entry = self.profile.signal(signal)
        if entry.esp32_gpio is None:
            raise ValueError(f"signal '{signal}' is not assigned to ESP32 GPIO (owner={entry.owner})")
        return entry.esp32_gpio

    def power_on(self) -> dict[str, Any]:
        # v1 placeholder until dedicated power-switch net is assigned.
        return {"ok": True, "implemented": False, "reason": "No dedicated power_on control net in current map"}

    def power_off(self) -> dict[str, Any]:
        return {"ok": True, "implemented": False, "reason": "No dedicated power_off control net in current map"}

    def reset(self, duration_ms: int = 120) -> dict[str, Any]:
        gpio = self._signal_gpio("reset_n")
        return self.gp(gpio).pulse(duration_ms=duration_ms, pulse_value=0, restore=1)

    def press_button(self, duration_ms: int = 120) -> dict[str, Any]:
        gpio = self._signal_gpio("button")
        return self.gp(gpio).pulse(duration_ms=duration_ms, pulse_value=1, restore=0)

    def enter_test_mode(self, enabled: bool = True) -> dict[str, Any]:
        gpio = self._signal_gpio("gp45_tst_cmd")
        return self.gp(gpio).set(1 if enabled else 0)

    def read_cap_status(self) -> dict[str, Any]:
        gpio = self._signal_gpio("cap_status")
        return self.gp(gpio).read()

    def uart_send(self, text: str, append_newline: bool = True) -> dict[str, Any]:
        return self._call_bridge("uart_write", text=text, append_newline=append_newline, drain=True)

    def uart_read(self, max_bytes: int = 256, timeout_ms: int = 100) -> dict[str, Any]:
        return self._call_bridge("uart_read", max_bytes=max_bytes, timeout_ms=timeout_ms)

    def connect(self) -> None:
        serial_config = getattr(self.bridge, "serial_config", None) or getattr(self.bridge, "config", None)
        had_explicit_port = bool(str(getattr(serial_config, "port", "") or "").strip())
        first_exc: Exception | None = None
        try:
            self.bridge.connect()
            self._assert_bridge_protocol()
            return
        except Exception as exc:
            first_exc = exc
            if had_explicit_port:
                raise RuntimeError(f"ESP32 bridge protocol preflight failed: {first_exc}") from first_exc

            candidates: list[str] = []
            try:
                for candidate in self.bridge.list_candidate_ports():
                    device = str(getattr(candidate, "device", "") or "").strip()
                    if device:
                        candidates.append(device)
            except Exception:
                pass

            errors: list[str] = [f"initial:auto -> {first_exc}"]
            current_active = str(getattr(self.bridge, "active_port", "") or "")
            for candidate in candidates:
                if candidate == current_active:
                    continue
                try:
                    self.bridge.close()
                except Exception:
                    pass
                try:
                    config = self._clone_serial_config_with_port(serial_config, candidate, auto_port=False)
                    probe = EspGpioBridge(config)
                    probe.connect()
                    self.bridge = probe
                    self._assert_bridge_protocol()
                    return
                except Exception as probe_exc:
                    errors.append(f"{candidate} -> {probe_exc}")
                    continue

            raise RuntimeError(
                "ESP32 bridge protocol preflight failed for all auto-detected ports. "
                f"Errors: {'; '.join(errors)}"
            ) from first_exc

    def close(self) -> None:
        self.bridge.close()
