"""The stable chronological queue shared by discrete-event runtimes."""

from collections.abc import Iterator
from heapq import heappop, heappush
from typing import Generic, TypeVar

from app.simulation.errors import SimulationRuntimeError

Event = TypeVar("Event")


class EventQueue(Generic[Event]):
    def __init__(self) -> None:
        self._entries: list[tuple[float, int, Event]] = []
        self._order = 0

    def __bool__(self) -> bool:
        return bool(self._entries)

    def has_event_at(self, time: float) -> bool:
        return bool(self._entries) and self._entries[0][0] == time

    def push(self, time: float, event: Event) -> None:
        heappush(self._entries, (time, self._order, event))
        self._order += 1

    def through(self, end: float, max_events: int) -> Iterator[tuple[float, Event]]:
        processed = 0
        while self._entries:
            if processed >= max_events:
                raise SimulationRuntimeError(
                    "max_events_exceeded",
                    f"仿真事件数量超过上限 {max_events}",
                )
            if self._entries[0][0] > end:
                return
            time, _, event = heappop(self._entries)
            processed += 1
            yield time, event
