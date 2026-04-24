"""Compatibility layer for ESP32 bridge API.

Primary implementation lives in the external `esp32-mcp-io-extender` package.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_IMPORT_HINT = (
    "ESP32 bridge backend is not installed. Install with:\n"
    "  pip install 'benchd-service'"
)


try:
    from esp32_mcp_io_extender import (  # type: ignore
        PROTOCOL_NAME,
        DeviceError,
        EspGpioBridge,
        GpioBridgeError,
        PortCandidate,
        SerialConfig,
        TransportError,
        config_from_env,
    )
    EXTERNAL_BACKEND_AVAILABLE = True
except ImportError as _import_error:  # pragma: no cover - exercised in integration envs
    EXTERNAL_BACKEND_AVAILABLE = False
    _IMPORT_ERROR = _import_error

    PROTOCOL_NAME = "esp32-gpio-jsonl"

    class GpioBridgeError(RuntimeError):
        pass

    class DeviceError(GpioBridgeError):
        pass

    class TransportError(GpioBridgeError):
        pass

    @dataclass(slots=True)
    class SerialConfig:
        port: str | None = None
        baudrate: int = 115200
        timeout: float = 2.0
        boot_wait_s: float = 0.8
        reconnect_retries: int = 2
        reconnect_backoff_s: float = 0.25
        auto_port: bool = True

    @dataclass(slots=True)
    class PortCandidate:
        device: str
        description: str
        score: int

    class EspGpioBridge:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError(_IMPORT_HINT) from _IMPORT_ERROR

        @staticmethod
        def list_candidate_ports() -> list[PortCandidate]:
            return []

    def config_from_env() -> SerialConfig:
        raise RuntimeError(_IMPORT_HINT) from _IMPORT_ERROR


__all__ = [
    "PROTOCOL_NAME",
    "DeviceError",
    "EspGpioBridge",
    "GpioBridgeError",
    "PortCandidate",
    "SerialConfig",
    "TransportError",
    "config_from_env",
    "EXTERNAL_BACKEND_AVAILABLE",
]
