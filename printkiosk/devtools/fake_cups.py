"""A fake CUPS for tests and offline development. Activated only with PRINTKIOSK_DEV=1."""
from __future__ import annotations

import threading

from printkiosk import cups_client as cc
from printkiosk.cups_client import CupsClient, PrinterStatus, map_printer_status


class FakeCups(CupsClient):
    """scenario: ok | hang (never completes) | hang_once (first job hangs) | abort (CUPS aborts the job)
    A job completes after `complete_after` job_state() polls."""

    def __init__(self, scenario: str = "ok", complete_after: int = 1):
        self.scenario = scenario
        self.complete_after = complete_after
        self.lock = threading.Lock()
        self.printed: list[dict] = []        # every print_file call
        self.cancelled: list[int] = []
        self.restarts = 0
        self._polls: dict[int, int] = {}
        self._next_id = 100
        self._reasons: list[str] = ["none"]
        self._ipp_state = 3
        self.exists = True
        self.down = False                    # simulate CUPS being unavailable
        self.submitted_files: list[bytes] = []

    # ---- controls for tests --------------------------------------------
    def set_fault(self, *reasons: str, ipp_state: int = 5) -> None:
        self._reasons, self._ipp_state = list(reasons), ipp_state

    def clear_fault(self) -> None:
        self._reasons, self._ipp_state = ["none"], 3

    # ---- CupsClient -----------------------------------------------------
    def printer_status(self) -> PrinterStatus:
        if self.down:
            raise cc.CupsError("cups is down")
        return map_printer_status(self._ipp_state, self._reasons, ["Black"], [80])

    def print_file(self, path: str, title: str, options: dict) -> int:
        if self.down:
            raise cc.CupsError("cups is down")
        with self.lock:
            self._next_id += 1
            jid = self._next_id
            with open(path, "rb") as fh:
                self.submitted_files.append(fh.read())
            self.printed.append({"job_id": jid, "title": title, "options": dict(options)})
            self._polls[jid] = 0
            return jid

    def job_state(self, job_id: int) -> str:
        with self.lock:
            if job_id not in self._polls:
                return cc.UNKNOWN
            self._polls[job_id] += 1
            first = self.printed and self.printed[0]["job_id"] == job_id
            if self.scenario == "hang" or (self.scenario == "hang_once" and first):
                return cc.PROCESSING
            if self.scenario == "abort":
                return cc.ABORTED
            return cc.COMPLETED if self._polls[job_id] >= self.complete_after else cc.PROCESSING

    def cancel_job(self, job_id: int) -> None:
        with self.lock:
            self.cancelled.append(job_id)

    def restart_queue(self) -> None:
        self.restarts += 1

    def printer_exists(self) -> bool:
        return self.exists
