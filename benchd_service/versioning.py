from __future__ import annotations

BENCHD_API_VERSION = "2.0"
BENCHD_CLIENT_COMPAT = {
    "hardware-tools": {
        "min": "0.3.0",
        "max": "0.3.x",
    }
}


def api_major(version: str) -> str:
    return str(version or "").split(".", 1)[0]
