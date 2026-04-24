from __future__ import annotations

import json
from concurrent import futures
from typing import Any

from .events import EventBus

try:
    import grpc
except ImportError:  # pragma: no cover - runtime dependency
    grpc = None  # type: ignore


def _deserialize_request(raw: bytes | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
        if isinstance(value, dict):
            return value
    except Exception:
        pass
    return {}


def _serialize_event(event: dict[str, Any]) -> bytes:
    return json.dumps(event, sort_keys=True).encode("utf-8")


class GrpcTelemetryServer:
    """gRPC telemetry server with a JSON-over-bytes stream method.

    Service: `benchd.Telemetry`
    Method:  `StreamEvents` (unary-stream)
    Request payload (JSON):
      {"since_event_id": "123"}
    Response payload (JSON): event dict
    """

    def __init__(
        self,
        *,
        event_bus: EventBus,
        host: str,
        port: int,
        max_workers: int = 4,
    ) -> None:
        if grpc is None:  # pragma: no cover
            raise RuntimeError(
                "gRPC telemetry requires grpcio. Install with: pip install 'benchd-service'"
            )

        self._event_bus = event_bus
        self._server = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
        self._server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler(
                    "benchd.Telemetry",
                    {
                        "StreamEvents": grpc.unary_stream_rpc_method_handler(
                            self._stream_events,
                            request_deserializer=_deserialize_request,
                            response_serializer=_serialize_event,
                        )
                    },
                ),
            )
        )
        bound_port = int(self._server.add_insecure_port(f"{host}:{int(port)}"))
        if bound_port <= 0:
            raise RuntimeError(f"failed to bind gRPC telemetry on {host}:{int(port)}")
        self._bind_address = f"{host}:{bound_port}"

    @property
    def bind_address(self) -> str:
        return self._bind_address

    def start(self) -> None:
        self._server.start()

    def stop(self, *, grace_s: float = 1.0) -> None:
        self._server.stop(grace=float(grace_s)).wait()

    def _stream_events(self, request: dict[str, Any], context: Any):
        since_event_id = str(request.get("since_event_id") or "").strip() or None

        def _stop() -> bool:
            try:
                return not context.is_active()
            except Exception:
                return True

        for event in self._event_bus.iter_events(since_event_id=since_event_id, stop=_stop, wait_timeout_s=1.0):
            yield event
