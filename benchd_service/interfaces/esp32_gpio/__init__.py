"""ESP32 bridge interface re-exported from esp32-mcp-io-extender."""

from .device import (
    DeviceError,
    EspGpioBridge,
    GpioBridgeError,
    PortCandidate,
    PROTOCOL_NAME,
    SerialConfig,
    TransportError,
    config_from_env,
)

__all__ = [
    "DeviceError",
    "EspGpioBridge",
    "GpioBridgeError",
    "PortCandidate",
    "PROTOCOL_NAME",
    "SerialConfig",
    "TransportError",
    "config_from_env",
]
