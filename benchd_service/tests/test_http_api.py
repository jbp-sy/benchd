from __future__ import annotations

import threading

from benchd_service.client import BenchdHttpClient
from benchd_service.http_api import BenchdHttpServer
from benchd_service.service import BenchService


class _FakeRuntime:
    def close(self) -> None:
        return

    def get_instruments(self, *, refresh: bool = False):
        return {
            "detection": {"esp32_available": True},
            "capabilities": {"uut.reset": True, "capture.saleae.start": True, "capture.ppk2.start": True},
            "refresh": refresh,
        }

    def get_capabilities(self, *, refresh: bool = False):
        return {
            "capabilities": {
                "uut.reset": {"available": True, "connected": False, "required_instrument": "esp32_bridge"},
            },
            "refresh": refresh,
        }

    def get_endpoints(self):
        return {"endpoints": [{"method": "GET", "path": "/v1/capabilities"}], "actions": []}

    def disconnect(self, targets=None, force=False):
        return {"ok": True, "targets": list(targets or ["esp32", "ppk2"]), "force": bool(force)}

    def invoke_action(self, action: str, payload: dict | None = None):
        return {"ok": True, "action": action, "payload": payload or {}}


def test_http_api_routes() -> None:
    service = BenchService(runtime=_FakeRuntime())
    server = BenchdHttpServer(("127.0.0.1", 0), service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        host, port = server.server_address
        client = BenchdHttpClient(base_url=f"http://{host}:{port}")

        health = client.health()
        assert health["ok"] is True
        assert "api_version" in health
        assert "readiness" in health

        instruments = client.detect(refresh=False)
        assert instruments["detection"]["esp32_available"] is True

        capabilities = client.capabilities(refresh=True)
        assert capabilities["capabilities"]["uut.reset"]["available"] is True

        endpoints = client.endpoints()
        assert endpoints["endpoints"][0]["path"] == "/v1/capabilities"

        disconnect = client.disconnect(targets=["esp32"], force=True)
        assert disconnect["ok"] is True
        assert disconnect["force"] is True

        action = client.invoke_action("uut.reset", {"duration_ms": 90})
        assert action["ok"] is True
        assert action["action"] == "uut.reset"
    finally:
        server.shutdown()
        server.server_close()
