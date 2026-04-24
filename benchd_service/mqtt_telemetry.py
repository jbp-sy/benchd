from __future__ import annotations

import json
import re
from typing import Any

from .events import EventBus

try:
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover - runtime dependency
    mqtt = None  # type: ignore


_TOPIC_SANITIZER = re.compile(r"[^a-zA-Z0-9_./-]+")


def _safe_topic_suffix(kind: str) -> str:
    text = kind.replace(".", "/")
    return _TOPIC_SANITIZER.sub("_", text).strip("/") or "unknown"


class MqttTelemetryPublisher:
    """Best-effort MQTT event publisher for benchd event stream."""

    def __init__(
        self,
        *,
        event_bus: EventBus,
        host: str,
        port: int,
        topic_prefix: str,
    ) -> None:
        if mqtt is None:  # pragma: no cover
            raise RuntimeError(
                "MQTT telemetry requires paho-mqtt. Install with: pip install 'benchd-service'"
            )

        self._topic_prefix = str(topic_prefix).strip().strip("/") or "benchd/events"
        self._client = mqtt.Client()
        self._client.connect(str(host), int(port), keepalive=60)
        self._client.loop_start()

        event_bus.add_listener(self._on_event)

    def _on_event(self, event: dict[str, Any]) -> None:
        payload = json.dumps(event, sort_keys=True)
        topic_all = f"{self._topic_prefix}/all"
        topic_kind = f"{self._topic_prefix}/{_safe_topic_suffix(str(event.get('kind', 'unknown')))}"
        self._client.publish(topic_all, payload=payload, qos=0, retain=False)
        self._client.publish(topic_kind, payload=payload, qos=0, retain=False)

    def stop(self) -> None:
        try:
            self._client.loop_stop()
        finally:
            self._client.disconnect()
