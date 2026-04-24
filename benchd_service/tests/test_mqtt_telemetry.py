from __future__ import annotations

from types import SimpleNamespace

import benchd_service.mqtt_telemetry as mqtt_telemetry
from benchd_service.events import EventBus


class _FakeClient:
    def __init__(self) -> None:
        self.published: list[tuple[str, str, int, bool]] = []
        self.connected: tuple[str, int, int] | None = None
        self.loop_started = False
        self.disconnected = False

    def connect(self, host: str, port: int, keepalive: int = 60):
        self.connected = (host, port, keepalive)

    def loop_start(self):
        self.loop_started = True

    def publish(self, topic: str, payload: str, qos: int, retain: bool):
        self.published.append((topic, payload, qos, retain))

    def loop_stop(self):
        self.loop_started = False

    def disconnect(self):
        self.disconnected = True


def test_mqtt_publishes_to_all_and_kind_topics(monkeypatch) -> None:
    fake_client = _FakeClient()
    monkeypatch.setattr(
        mqtt_telemetry,
        "mqtt",
        SimpleNamespace(Client=lambda: fake_client),
    )

    bus = EventBus(max_events=10)
    publisher = mqtt_telemetry.MqttTelemetryPublisher(
        event_bus=bus,
        host="127.0.0.1",
        port=1883,
        topic_prefix="halo/benchd",
    )

    bus.publish("run.completed", {"run_id": "abc"})

    assert fake_client.connected == ("127.0.0.1", 1883, 60)
    assert any(topic == "halo/benchd/all" for topic, *_ in fake_client.published)
    assert any(topic == "halo/benchd/run/completed" for topic, *_ in fake_client.published)

    publisher.stop()
    assert fake_client.disconnected is True
