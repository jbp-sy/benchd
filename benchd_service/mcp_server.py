from __future__ import annotations

import json
from typing import Any

from .client import BenchdHttpClient

try:
    from fastmcp import FastMCP
except ImportError:  # pragma: no cover - runtime dependency
    FastMCP = None  # type: ignore


def _loads_dict(text: str | None) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("payload_json must decode to an object")
    return data


def _loads_list(text: str | None) -> list[str] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("targets_json must decode to an array")
    return [str(item) for item in data]


def run_mcp_server(*, benchd_url: str = "http://127.0.0.1:8787") -> None:
    if FastMCP is None:  # pragma: no cover
        raise RuntimeError(
            "benchd MCP adapter requires fastmcp. Install with: pip install 'benchd-service'"
        )

    client = BenchdHttpClient(base_url=benchd_url)
    mcp = FastMCP("benchd")

    @mcp.tool()
    def detect(refresh: bool = False) -> dict[str, Any]:
        return client.detect(refresh=bool(refresh))

    @mcp.tool()
    def capabilities(refresh: bool = False) -> dict[str, Any]:
        return client.capabilities(refresh=bool(refresh))

    @mcp.tool()
    def endpoints() -> dict[str, Any]:
        return client.endpoints()

    @mcp.tool()
    def disconnect(targets_json: str = "[]", force: bool = False) -> dict[str, Any]:
        return client.disconnect(targets=_loads_list(targets_json), force=bool(force))

    @mcp.tool()
    def invoke_action(action: str, payload_json: str = "{}") -> dict[str, Any]:
        return client.invoke_action(action=action, payload=_loads_dict(payload_json))

    mcp.run()
