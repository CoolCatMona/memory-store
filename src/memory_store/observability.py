"""Operation progress and timing primitives.

The event type defines phase, count, timing, and correlation fields. It also
stores a caller-supplied message. Callers must keep that message free of memory
content, queries, paths, diffs, and credentials.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Literal
from uuid import uuid4

EventStatus = Literal["started", "progress", "completed", "failed", "warning", "skipped"]


@dataclass(frozen=True)
class OperationEvent:
    """Describe one operation progress event.

    Attributes:
        operation_id: Correlation identifier for one operation.
        operation: Stable low-cardinality operation name.
        phase: Stable phase name within the operation.
        status: Event status.
        message: Caller-supplied progress description. Callers must exclude
            sensitive content.
        elapsed_ms: Milliseconds since the operation reporter was created.
        current: Optional completed work count.
        total: Optional total work count.
        items_current: Optional completed item count within the phase.
        items_total: Optional total item count within the phase.
    """

    operation_id: str
    operation: str
    phase: str
    status: EventStatus
    message: str
    elapsed_ms: int
    current: int | None = None
    total: int | None = None
    items_current: int | None = None
    items_total: int | None = None

    def to_dict(self) -> dict[str, str | int | None]:
        """Return a JSON-serializable event dictionary.

        Returns:
            Event fields with absent progress counts omitted.
        """

        result: dict[str, str | int | None] = {
            "operation_id": self.operation_id,
            "operation": self.operation,
            "phase": self.phase,
            "status": self.status,
            "message": self.message,
            "elapsed_ms": self.elapsed_ms,
        }
        if self.current is not None:
            result["current"] = self.current
        if self.total is not None:
            result["total"] = self.total
        if self.items_current is not None:
            result["items_current"] = self.items_current
        if self.items_total is not None:
            result["items_total"] = self.items_total
        return result


EventSink = Callable[[OperationEvent], None]


def should_report_progress(current: int, total: int, max_updates: int = 20) -> bool:
    """Return whether a bounded progress update should be emitted.

    Args:
        current: Current completed item count.
        total: Total item count.
        max_updates: Approximate maximum intermediate updates.

    Returns:
        True for the first, last, and evenly spaced progress points.
    """

    if total <= 0 or current in {1, total}:
        return True
    interval = max(1, total // max(1, max_updates))
    return current % interval == 0


class OperationReporter:
    """Collect and publish progress events for one operation."""

    def __init__(
        self,
        operation: str,
        sink: EventSink | None = None,
        operation_id: str | None = None,
    ) -> None:
        """Initialize an operation reporter.

        Args:
            operation: Stable low-cardinality operation name.
            sink: Optional callback invoked for every event.
            operation_id: Optional caller-provided correlation identifier.
        """

        self.operation = operation
        self.operation_id = operation_id or uuid4().hex
        self.sink = sink
        self.started = monotonic()
        self.events: list[OperationEvent] = []

    def emit(
        self,
        phase: str,
        message: str,
        *,
        status: EventStatus = "progress",
        current: int | None = None,
        total: int | None = None,
        items_current: int | None = None,
        items_total: int | None = None,
    ) -> OperationEvent:
        """Record and publish one operation event.

        Args:
            phase: Stable phase name.
            message: Caller-supplied progress description. Callers must exclude
                sensitive content.
            status: Event status.
            current: Optional completed work count.
            total: Optional total work count.
            items_current: Optional completed item count within the phase.
            items_total: Optional total item count within the phase.

        Returns:
            Published operation event.
        """

        event = OperationEvent(
            operation_id=self.operation_id,
            operation=self.operation,
            phase=phase,
            status=status,
            message=message,
            elapsed_ms=max(0, int((monotonic() - self.started) * 1000)),
            current=current,
            total=total,
            items_current=items_current,
            items_total=items_total,
        )
        self.events.append(event)
        if self.sink is not None:
            try:
                self.sink(event)
            except Exception:  # noqa: BLE001 - observability must not break the operation
                pass
        return event

    def explanation(self) -> dict[str, object]:
        """Return the operation correlation id and collected timeline.

        Returns:
            JSON-serializable operation explanation.
        """

        return {
            "operation_id": self.operation_id,
            "operation": self.operation,
            "duration_ms": max(0, int((monotonic() - self.started) * 1000)),
            "timeline": [event.to_dict() for event in self.events],
        }
