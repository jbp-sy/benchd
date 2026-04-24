from __future__ import annotations

from typing import Any

from .capabilities import BenchCapabilityRuntime


class BenchService:
    """Instrument-only service used by HTTP and MCP frontends."""

    def __init__(self, *, runtime: BenchCapabilityRuntime):
        self._runtime = runtime

    def close(self) -> None:
        self._runtime.close()

    def get_instruments(self, *, refresh: bool = False) -> dict[str, Any]:
        return self._runtime.get_instruments(refresh=refresh)

    def refresh_instruments(self) -> dict[str, Any]:
        return self.get_instruments(refresh=True)

    def invoke_action(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._runtime.invoke_action(action, payload)
