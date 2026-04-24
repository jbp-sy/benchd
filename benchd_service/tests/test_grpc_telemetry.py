from __future__ import annotations

import json

import pytest

from benchd_service.events import EventBus
from benchd_service.grpc_telemetry import GrpcTelemetryServer, grpc


@pytest.mark.skipif(grpc is None, reason="grpcio not installed")
def test_grpc_stream_emits_events_in_order() -> None:
    bus = EventBus(max_events=100)
    server = GrpcTelemetryServer(event_bus=bus, host="127.0.0.1", port=0)
    server.start()

    try:
        channel = grpc.insecure_channel(server.bind_address)
        call = channel.unary_stream(
            "/benchd.Telemetry/StreamEvents",
            request_serializer=lambda data: json.dumps(data).encode("utf-8"),
            response_deserializer=lambda raw: json.loads(raw.decode("utf-8")),
        )

        stream = call({"since_event_id": "0"})

        bus.publish("alpha", {"x": 1})
        bus.publish("beta", {"x": 2})

        first = next(stream)
        second = next(stream)

        assert first["kind"] == "alpha"
        assert second["kind"] == "beta"
        assert int(second["event_id"]) > int(first["event_id"])
    finally:
        server.stop(grace_s=0.2)
