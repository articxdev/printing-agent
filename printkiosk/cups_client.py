"""CUPS access. Uses pycups when available (apt: python3-cups), otherwise the lp/lpstat CLI.

Everything else in the agent talks to the small `CupsClient` interface, so it can be faked in tests.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field

# job states returned by job_state()
PENDING, HELD, PROCESSING, STOPPED, CANCELED, ABORTED, COMPLETED, UNKNOWN = (
    "pending", "held", "processing", "stopped", "canceled", "aborted", "completed", "unknown",
)
_IPP_JOB_STATES = {3: PENDING, 4: HELD, 5: PROCESSING, 6: STOPPED, 7: CANCELED, 8: ABORTED, 9: COMPLETED}
_IPP_PRINTER_STATES = {3: "idle", 4: "printing", 5: "stopped"}

_OFFLINE = {"offline", "shutdown"}
_FAULT = {
    "media-jam", "media-empty", "media-needed", "door-open", "cover-open", "interlock-open",
    "marker-supply-empty", "toner-empty", "input-tray-missing", "output-tray-missing", "output-area-full",
    "spool-area-full", "other",
}
_SUFFIXES = ("-error", "-warning", "-report")


@dataclass
class PrinterStatus:
    state: str                       # idle | printing | error | offline | stopped | unknown
    paper: str = "unknown"           # ok | empty | jam | unknown
    ink: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    healthy: bool = True

    def describe(self) -> str:
        why = ",".join(self.reasons) if self.reasons else "none"
        return f"state={self.state}, paper={self.paper}, reasons={why}"[:200]


def _base(reason: str) -> str:
    r = reason.strip().lower()
    for s in _SUFFIXES:
        if r.endswith(s):
            return r[: -len(s)]
    return r


def map_printer_status(ipp_state: int | None, reasons, marker_names=None, marker_levels=None) -> PrinterStatus:
    """Turn raw CUPS/IPP attributes into the small vocabulary the backend understands."""
    if isinstance(reasons, str):
        reasons = [reasons]
    reasons = [str(r) for r in (reasons or []) if str(r).lower() != "none"]
    bases = {_base(r) for r in reasons}
    state = _IPP_PRINTER_STATES.get(ipp_state if isinstance(ipp_state, int) else -1, "unknown")

    paper = "unknown"
    if "media-jam" in bases:
        paper = "jam"
    elif bases & {"media-empty", "media-needed"}:
        paper = "empty"

    if bases & _OFFLINE:
        state = "offline"
    elif bases & _FAULT:
        state = "error"
    elif state == "stopped":
        state = "stopped"

    ink: dict = {}
    names = list(marker_names or [])
    levels = list(marker_levels or [])
    for n, lv in zip(names, levels):
        try:
            lv = int(lv)
        except (TypeError, ValueError):
            continue
        if 0 <= lv <= 100:           # negative values mean "unknown"
            ink[str(n)] = lv
    healthy = state in ("idle", "printing") and paper not in ("empty", "jam")
    return PrinterStatus(state=state, paper=paper, ink=ink, reasons=reasons, healthy=healthy)


class CupsError(Exception):
    pass


class CupsClient:
    """Interface."""

    def printer_status(self) -> PrinterStatus: raise NotImplementedError
    def print_file(self, path: str, title: str, options: dict) -> int: raise NotImplementedError
    def job_state(self, job_id: int) -> str: raise NotImplementedError
    def cancel_job(self, job_id: int) -> None: raise NotImplementedError
    def restart_queue(self) -> None: raise NotImplementedError
    def printer_exists(self) -> bool: raise NotImplementedError


class PyCupsClient(CupsClient):
    def __init__(self, printer: str):
        import cups  # noqa: F401  (provided by the apt package python3-cups)
        self._cups = cups
        self.printer = printer

    def _conn(self):
        try:
            return self._cups.Connection()
        except RuntimeError as e:
            raise CupsError(f"cannot connect to CUPS: {e}") from None

    def printer_status(self) -> PrinterStatus:
        conn = self._conn()
        try:
            a = conn.getPrinterAttributes(self.printer)
        except self._cups.IPPError as e:
            raise CupsError(f"printer not found or unavailable: {e}") from None
        return map_printer_status(
            a.get("printer-state"), a.get("printer-state-reasons", []),
            a.get("marker-names", []), a.get("marker-levels", []),
        )

    def print_file(self, path: str, title: str, options: dict) -> int:
        conn = self._conn()
        try:
            return int(conn.printFile(self.printer, path, title, {k: str(v) for k, v in options.items()}))
        except self._cups.IPPError as e:
            raise CupsError(f"could not submit the print job: {e}") from None

    def job_state(self, job_id: int) -> str:
        conn = self._conn()
        try:
            a = conn.getJobAttributes(job_id, requested_attributes=["job-state"])
        except self._cups.IPPError:
            return UNKNOWN
        return _IPP_JOB_STATES.get(a.get("job-state"), UNKNOWN)

    def cancel_job(self, job_id: int) -> None:
        try:
            self._conn().cancelJob(job_id, purge_job=True)
        except self._cups.IPPError:
            pass

    def restart_queue(self) -> None:
        conn = self._conn()
        for fn in (conn.enablePrinter, conn.acceptJobs):
            try:
                fn(self.printer)
            except self._cups.IPPError:
                pass  # needs the lpadmin group; failure is not fatal

    def printer_exists(self) -> bool:
        return self.printer in self._conn().getPrinters()


class CliCupsClient(CupsClient):
    """Fallback that shells out to lp / lpstat / cancel (argument lists, never a shell)."""

    def __init__(self, printer: str):
        self.printer = printer

    def _run(self, args: list[str], timeout: float = 20.0) -> str:
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise CupsError(f"{args[0]} failed: {e.__class__.__name__}") from None
        if p.returncode != 0:
            raise CupsError(f"{args[0]} failed: {(p.stderr or p.stdout).strip()[:200]}")
        return p.stdout

    def printer_status(self) -> PrinterStatus:
        out = self._run(["lpstat", "-l", "-p", self.printer])
        low = out.lower()
        ipp = 3
        if "now printing" in low or "processing" in low:
            ipp = 4
        if "disabled" in low or "stopped" in low:
            ipp = 5
        reasons: list[str] = []
        for line in out.splitlines():
            if line.strip().lower().startswith("alerts:"):
                reasons += [r for r in re.split(r"[\s,]+", line.split(":", 1)[1].strip()) if r]
        if "unable to" in low or "offline" in low:
            reasons.append("offline-report")
        return map_printer_status(ipp, reasons)

    def print_file(self, path: str, title: str, options: dict) -> int:
        args = ["lp", "-d", self.printer, "-t", title]
        for k, v in options.items():
            if k == "copies":
                args += ["-n", str(v)]
            else:
                args += ["-o", f"{k}={v}"]
        args.append(path)
        out = self._run(args)
        m = re.search(r"request id is \S+-(\d+)", out)
        if not m:
            raise CupsError("could not read the job id from lp")
        return int(m.group(1))

    def job_state(self, job_id: int) -> str:
        tag = f"{self.printer}-{job_id}"
        try:
            active = self._run(["lpstat", "-W", "not-completed", "-o", self.printer])
            if re.search(rf"^{re.escape(tag)}\s", active, re.M):
                return PROCESSING
            done = self._run(["lpstat", "-W", "completed", "-o", self.printer])
            if re.search(rf"^{re.escape(tag)}\s", done, re.M):
                return COMPLETED
        except CupsError:
            pass
        return UNKNOWN

    def cancel_job(self, job_id: int) -> None:
        try:
            self._run(["cancel", f"{self.printer}-{job_id}"])
        except CupsError:
            pass

    def restart_queue(self) -> None:
        for cmd in ("cupsenable", "cupsaccept"):
            try:
                self._run([cmd, self.printer])
            except CupsError:
                pass

    def printer_exists(self) -> bool:
        try:
            self._run(["lpstat", "-p", self.printer])
            return True
        except CupsError:
            return False


def make_cups_client(printer: str, backend: str = "auto") -> CupsClient:
    if backend == "fake":
        if os.environ.get("PRINTKIOSK_DEV") != "1":
            raise CupsError("cups_backend 'fake' is only allowed when PRINTKIOSK_DEV=1")
        from printkiosk.devtools.fake_cups import FakeCups
        return FakeCups()
    if backend in ("auto", "pycups"):
        try:
            return PyCupsClient(printer)
        except ImportError:
            if backend == "pycups":
                raise CupsError("pycups is not installed (apt install python3-cups)") from None
    return CliCupsClient(printer)


_PAGE_RANGE_OK = re.compile(r"^[0-9][0-9,\- ]{0,99}$")


def build_cups_options(mapping: dict, extra: dict, copies: int, color: bool, page_range: str) -> dict:
    """Map the job's options to CUPS option names (configurable per printer)."""
    opts = {str(k): str(v) for k, v in extra.items()}
    if mapping.get("copies"):
        opts[mapping["copies"]] = str(copies)
    cm = mapping.get("color")
    if isinstance(cm, dict):
        opts[cm["option"]] = cm["color"] if color else cm["mono"]
    if page_range and mapping.get("page_ranges"):
        opts[mapping["page_ranges"]] = page_range.replace(" ", "")
    return opts


def valid_page_range(value: str) -> bool:
    return value == "" or bool(_PAGE_RANGE_OK.match(value))
