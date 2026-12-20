from __future__ import annotations

import shutil
import threading


def cpu_temperature() -> float | None:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as fh:
            return round(int(fh.read().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def disk_free_mb(path: str) -> int | None:
    try:
        return int(shutil.disk_usage(path).free // (1024 * 1024))
    except OSError:
        return None


class HealthGate:
    """Decides whether the agent may take new jobs.

    After a printer fault the agent stops taking jobs and only resumes after N consecutive
    healthy heartbeats."""

    def __init__(self, healthy_needed: int = 3):
        self.needed = healthy_needed
        self._lock = threading.Lock()
        self.fault_reason: str | None = None
        self.streak = 0
        self.last_healthy = True

    def set_fault(self, reason: str) -> None:
        with self._lock:
            self.fault_reason = reason
            self.streak = 0

    def record(self, healthy: bool) -> None:
        with self._lock:
            self.last_healthy = healthy
            self.streak = self.streak + 1 if healthy else 0
            if self.fault_reason and self.streak >= self.needed:
                self.fault_reason = None

    def can_take_jobs(self) -> bool:
        with self._lock:
            return self.fault_reason is None and self.last_healthy
