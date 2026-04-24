from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any


def now_unix_s() -> float:
    return time.time()


class EventBus:
    """In-memory event bus with bounded history and blocking iteration."""

    def __init__(self, *, max_events: int = 2000):
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._next_event_id = 1
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._condition = threading.Condition()

    def add_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        with self._condition:
            self._listeners.append(listener)

    def publish(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._condition:
            event = {
                "event_id": str(self._next_event_id),
                "timestamp_unix_s": now_unix_s(),
                "kind": str(kind),
                "payload": payload,
            }
            self._next_event_id += 1
            self._events.append(event)
            listeners = list(self._listeners)
            self._condition.notify_all()

        for listener in listeners:
            try:
                listener(event)
            except Exception:
                # Telemetry listeners must be best-effort and non-fatal.
                continue

        return event

    def snapshot(self) -> list[dict[str, Any]]:
        with self._condition:
            return [dict(item) for item in self._events]

    def iter_events(
        self,
        *,
        since_event_id: str | None = None,
        stop: Callable[[], bool] | None = None,
        wait_timeout_s: float = 1.0,
    ) -> Iterator[dict[str, Any]]:
        last_id = 0
        if since_event_id:
            try:
                last_id = int(since_event_id)
            except Exception:
                last_id = 0

        while True:
            with self._condition:
                ready = [evt for evt in self._events if int(evt["event_id"]) > last_id]
                if not ready:
                    if stop and stop():
                        return
                    self._condition.wait(timeout=max(float(wait_timeout_s), 0.1))
                    if stop and stop():
                        return
                    ready = [evt for evt in self._events if int(evt["event_id"]) > last_id]

            for evt in ready:
                try:
                    last_id = max(last_id, int(evt["event_id"]))
                except Exception:
                    pass
                yield dict(evt)


def encode_event_json(event: dict[str, Any]) -> bytes:
    return json.dumps(event, sort_keys=True).encode("utf-8")
