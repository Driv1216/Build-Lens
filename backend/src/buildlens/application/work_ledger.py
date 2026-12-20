"""Shared, monotone work accounting. Reservations survive interruption conservatively."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import Lock


class WorkLimit(Exception):
    def __init__(self, resource: str) -> None:
        self.resource = resource
        super().__init__(resource)


@dataclass
class Ledger:
    limits: dict[str, int]
    used: dict[str, int] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def charge(self, **amounts: int) -> None:
        with self._lock:
            for key, amount in amounts.items():
                if amount < 0 or key not in self.limits:
                    raise ValueError("Unknown resource or negative work.")
                if self.used.get(key, 0) + amount > self.limits[key]:
                    raise WorkLimit(key)
            for key, amount in amounts.items():
                self.used[key] = self.used.get(key, 0) + amount

    def remaining(self, key: str) -> int:
        with self._lock:
            return max(0, self.limits[key] - self.used.get(key, 0))

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self.used)

    def merge(self, usage: Mapping[str, int]) -> None:
        """Merge committed bookkeeping charges without resetting active counters."""
        with self._lock:
            for key, value in usage.items():
                if key not in self.limits or value < 0 or value > self.limits[key]:
                    raise WorkLimit(key)
            for key, value in usage.items():
                self.used[key] = max(self.used.get(key, 0), value)

    def child(self, allowances: Mapping[str, int]) -> "Ledger":
        with self._lock:
            if any(key not in self.limits or amount < 0 for key, amount in allowances.items()):
                raise ValueError("Invalid child allowance.")
            limits = {
                key: min(limit, self.used.get(key, 0) + allowances.get(key, 0))
                for key, limit in self.limits.items()
            }
            return Ledger(limits, self.used, self._lock)

    def reserve(self, **amounts: int) -> "Reservation":
        self.charge(**amounts)
        return Reservation(self, dict(amounts))


@dataclass
class Reservation:
    ledger: Ledger
    reserved: dict[str, int]
    settled: bool = False

    def settle(self, actual: Mapping[str, int]) -> None:
        with self.ledger._lock:
            if self.settled:
                raise ValueError("Reservation already settled.")
            if set(actual) != set(self.reserved) or any(
                amount < 0 or amount > self.reserved[key] for key, amount in actual.items()
            ):
                raise ValueError("Actual work must fit the reservation.")
            for key, amount in actual.items():
                self.ledger.used[key] -= self.reserved[key] - amount
            self.settled = True
