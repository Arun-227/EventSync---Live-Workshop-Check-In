"""Thread-safe Server-Sent Events (SSE) broadcaster for live multi-browser sync."""

from __future__ import annotations

import json
import queue
import threading
from typing import Any, Iterator

from app.db import utc_iso


class LiveEventBroadcaster:
    """Fan-out hub pushing committed state change notifications to open browsers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[str]] = set()

    def subscribe(self) -> queue.Queue[str]:
        """Register a browser client queue and return it."""
        client_queue: queue.Queue[str] = queue.Queue(maxsize=64)
        with self._lock:
            self._subscribers.add(client_queue)
        return client_queue

    def unsubscribe(self, client_queue: queue.Queue[str]) -> None:
        """Remove a disconnected browser queue."""
        with self._lock:
            self._subscribers.discard(client_queue)

    def subscriber_count(self) -> int:
        """Return active SSE listener count."""
        with self._lock:
            return len(self._subscribers)

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Broadcast a JSON SSE event to all connected clients."""
        envelope = {
            "event": event_type,
            "server_time": utc_iso(),
            "payload": payload,
        }
        frame = f"event: {event_type}\ndata: {json.dumps(envelope, ensure_ascii=True)}\n\n"
        with self._lock:
            dead: list[queue.Queue[str]] = []
            for sub in self._subscribers:
                try:
                    sub.put_nowait(frame)
                except queue.Full:
                    dead.append(sub)
            for sub in dead:
                self._subscribers.discard(sub)

    def stream(self, client_queue: queue.Queue[str], heartbeat_seconds: int = 8) -> Iterator[str]:
        """Yield SSE frames and periodic heartbeats so clients detect stale links."""
        try:
            hello = json.dumps({"server_time": utc_iso(), "status": "connected"})
            yield f"event: connected\ndata: {hello}\n\n"
            while True:
                try:
                    frame = client_queue.get(timeout=heartbeat_seconds)
                    yield frame
                except queue.Empty:
                    beat = json.dumps({"server_time": utc_iso()})
                    yield f"event: heartbeat\ndata: {beat}\n\n"
        finally:
            self.unsubscribe(client_queue)


broadcaster = LiveEventBroadcaster()
