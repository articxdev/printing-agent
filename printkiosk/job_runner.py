"""The agent: heartbeat thread + job loop. Never prints a job twice, never crashes on network errors."""
from __future__ import annotations

import logging
import os
import random
import threading
import time

from printkiosk import __version__
from printkiosk import cups_client as cc
from printkiosk.api_client import ApiClient, ApiError, DownloadError, Unauthorized, download_file
from printkiosk.backoff import Backoff
from printkiosk.config import Config
from printkiosk.cups_client import CupsClient, PrinterStatus
from printkiosk.health import HealthGate, cpu_temperature, disk_free_mb
from printkiosk.logutil import rl_log
from printkiosk.notify import NullNotifier
from printkiosk.securefile import clean_dir, secure_delete
from printkiosk.state_db import StateDb

log = logging.getLogger("printkiosk.agent")


class JobError(Exception):
    """A job failed. `reason` is safe to send to the backend. printer_fault pauses the kiosk."""

    def __init__(self, reason: str, printer_fault: bool = False):
        super().__init__(reason)
        self.reason = reason[:300]
        self.printer_fault = printer_fault


class ShutdownAbort(Exception):
    pass


class Agent:
    def __init__(self, cfg: Config, api: ApiClient, cups: CupsClient, db: StateDb, notifier=None, clock=time.monotonic):
        self.cfg, self.api, self.cups, self.db = cfg, api, cups, db
        self.notifier = notifier or NullNotifier()
        self.clock = clock
        self.stop = threading.Event()
        self.gate = HealthGate(cfg.healthy_heartbeats_to_resume)
        self.last_status: PrinterStatus | None = None
        self._status_lock = threading.Lock()
        self._report_backoff = Backoff(cfg.report_retry_base_seconds, 120)
        self._next_report_at = 0.0
        self.tmp_dir = os.path.join(cfg.state_dir, "tmp")
        self._rng = random.Random()

    # ================================================================ startup
    def prepare(self) -> None:
        os.makedirs(self.tmp_dir, mode=0o700, exist_ok=True)
        os.chmod(self.tmp_dir, 0o700)
        removed = clean_dir(self.tmp_dir)  # never keep customer files across restarts
        if removed:
            log.info("removed %d leftover temp file(s)", removed)
        self.recover()
        self.db.prune()

    def recover(self) -> None:
        """After a crash/reboot: decide the final status of every unfinished job WITHOUT printing anything."""
        for job in self.db.unfinished_jobs():
            if job.state == "printed":
                self.db.enqueue_report(job.job_id, "DONE")
            elif job.state == "failed":
                self.db.enqueue_report(job.job_id, "FAILED", job.error or "print failed")
            else:  # started / submitted
                outcome = cc.UNKNOWN
                if job.state == "submitted" and job.cups_job_id is not None:
                    try:
                        outcome = self.cups.job_state(job.cups_job_id)
                    except Exception:
                        outcome = cc.UNKNOWN
                if outcome == cc.COMPLETED:
                    self.db.set_state(job.job_id, "printed")
                    self.db.enqueue_report(job.job_id, "DONE")
                else:
                    if job.state == "submitted" and job.cups_job_id is not None and outcome in (cc.PENDING, cc.HELD, cc.PROCESSING, cc.STOPPED):
                        try:
                            self.cups.cancel_job(job.cups_job_id)  # do not let it print unexpectedly later
                        except Exception:
                            pass
                    reason = "agent restarted during printing"
                    self.db.set_state(job.job_id, "failed", error=reason)
                    self.db.enqueue_report(job.job_id, "FAILED", reason)
                    log.warning("recovered job %s as FAILED (%s)", job.job_id, reason)

    # ================================================================ heartbeat
    def current_printer_status(self) -> PrinterStatus:
        try:
            st = self.cups.printer_status()
        except Exception as e:  # CUPS down, printer missing, ...
            rl_log(log, logging.WARNING, "cups-status", f"cannot read printer status: {e}")
            st = PrinterStatus(state="offline", paper="unknown", ink={}, reasons=["cups-unavailable"], healthy=False)
        with self._status_lock:
            self.last_status = st
        return st

    def heartbeat_once(self) -> str:
        """Returns 'ok', 'unauthorized' or 'error'."""
        st = self.current_printer_status()
        self.gate.record(st.healthy)
        payload = {
            "printer_state": st.state, "paper_state": st.paper, "ink_levels": st.ink or None,
            "temperature": cpu_temperature(), "disk_free_mb": disk_free_mb(self.cfg.state_dir),
            "agent_version": __version__,
        }
        try:
            self.api.heartbeat(payload)
            return "ok"
        except Unauthorized:
            rl_log(log, logging.ERROR, "unauthorized-hb", "the server rejected the kiosk token (rotated or wrong?). Fix kiosk_token in the config.")
            return "unauthorized"
        except ApiError as e:
            rl_log(log, logging.WARNING, "hb-error", f"heartbeat failed: {e}")
            return "error"

    def _heartbeat_loop(self) -> None:
        backoff = Backoff(5, 120)
        while not self.stop.is_set():
            result = self.heartbeat_once()
            if result == "ok":
                backoff.reset()
                delay = self.cfg.heartbeat_seconds
            elif result == "unauthorized":
                delay = self.cfg.unauthorized_backoff_seconds
            else:
                delay = backoff.next_delay()
            if self.stop.wait(delay):
                break

    # ================================================================ main loops
    def run(self) -> None:
        self.prepare()
        self.heartbeat_once()
        self.notifier.ready()
        hb = threading.Thread(target=self._heartbeat_loop, name="heartbeat", daemon=True)
        hb.start()
        log.info("agent %s started (printer=%s)", __version__, self.cfg.printer_name)
        try:
            self._job_loop()
        finally:
            self.stop.set()
            self.notifier.stopping()
            hb.join(timeout=5)
            self.flush_reports(force=True)
            log.info("agent stopped")

    def _job_loop(self) -> None:
        backoff = Backoff(1, 60)
        while not self.stop.is_set():
            self.notifier.watchdog()
            self.flush_reports()
            if not self.gate.can_take_jobs():
                self.stop.wait(self.cfg.poll_interval_seconds)
                continue
            try:
                job = self.api.next_job()
            except Unauthorized:
                rl_log(log, logging.ERROR, "unauthorized-poll", "the server rejected the kiosk token; will retry later")
                self.stop.wait(self.cfg.unauthorized_backoff_seconds)
                continue
            except ApiError as e:
                rl_log(log, logging.WARNING, "poll-error", f"could not fetch jobs: {e}")
                self.stop.wait(backoff.next_delay())
                continue
            backoff.reset()
            if job is None:
                self.stop.wait(self.cfg.poll_interval_seconds + self._rng.uniform(0, self.cfg.poll_interval_seconds * 0.2))
                continue
            try:
                self.handle_job(job)
            except Exception:  # last line of defence: the loop must never die
                log.exception("unexpected error while handling a job")

    # ================================================================ job handling
    def handle_job(self, job: dict) -> None:
        try:
            job_id = int(job["job_id"])
            order_id = str(job["order_id"])
            url = str(job["download_url"])
        except (KeyError, TypeError, ValueError):
            log.error("received a malformed job; ignoring")
            return

        existing = self.db.get_job(job_id)
        if existing is not None:  # the same job delivered again: NEVER print twice
            log.warning("job %s was already handled (state=%s); not printing again", job_id, existing.state)
            if existing.state in ("printed", "reported"):
                self.db.enqueue_report(job_id, "DONE")
            elif existing.state != "failed":
                self.db.set_state(job_id, "failed", error="duplicate job delivery")
                self.db.enqueue_report(job_id, "FAILED", "duplicate job delivery")
            self.flush_reports()
            return

        self.db.start_job(job_id, order_id)
        path = os.path.join(self.tmp_dir, f"job_{job_id}.pdf")
        try:
            options = self._build_options(job)
            self._download(url, path)
            self._check_pdf(path)
            try:
                self.api.report_status(job_id, "PRINTING")  # best effort
            except ApiError:
                pass
            self._print_with_retry(job_id, order_id, path, options)
            self.db.set_state(job_id, "printed")
            self.db.enqueue_report(job_id, "DONE")
            log.info("job %s printed", job_id)
        except ShutdownAbort:
            log.warning("shutdown requested during job %s; it will be reconciled at next start", job_id)
            return
        except JobError as e:
            log.error("job %s failed: %s", job_id, e.reason)
            self.db.set_state(job_id, "failed", error=e.reason)
            self.db.enqueue_report(job_id, "FAILED", e.reason)
            if e.printer_fault:
                self.gate.set_fault(e.reason)
        finally:
            secure_delete(path)  # never keep customer files
        self.flush_reports()

    def _build_options(self, job: dict) -> dict:
        try:
            copies = int(job.get("copies", 1))
        except (TypeError, ValueError):
            copies = 0
        if not 1 <= copies <= 20:
            raise JobError("Invalid number of copies in the job")
        page_range = str(job.get("page_range") or "")
        if not cc.valid_page_range(page_range):
            raise JobError("Invalid page range in the job")
        return cc.build_cups_options(self.cfg.options, self.cfg.extra_options, copies, bool(job.get("color")), page_range)

    def _download(self, url: str, path: str) -> None:
        backoff = Backoff(self.cfg.download_retry_base_seconds, 30)
        last = "download failed"
        for attempt in range(1, self.cfg.download_retries + 1):
            self.notifier.watchdog()
            try:
                download_file(url, path, self.cfg.max_file_bytes, self.cfg.download_timeout_seconds)
                return
            except DownloadError as e:
                last = str(e)
                secure_delete(path)
                if not e.retryable or attempt == self.cfg.download_retries:
                    break
                if self.stop.wait(backoff.next_delay()):
                    raise ShutdownAbort()
        raise JobError(f"Could not download the file: {last}")

    def _check_pdf(self, path: str) -> None:
        try:
            with open(path, "rb") as fh:
                head = fh.read(5)
            size = os.path.getsize(path)
        except OSError:
            raise JobError("Downloaded file could not be read") from None
        if size == 0 or head != b"%PDF-":
            raise JobError("Downloaded file is not a valid PDF")
        if size > self.cfg.max_file_bytes:
            raise JobError("Downloaded file is larger than the allowed size")

    # ---------------------------------------------------------------- printing
    def _print_with_retry(self, job_id: int, order_id: str, path: str, options: dict) -> None:
        for attempt in (1, 2):
            try:
                cups_id = self.cups.print_file(path, f"order-{order_id}", options)
            except cc.CupsError as e:
                raise JobError(f"Could not send the job to the printer: {e}", printer_fault=True) from None
            self.db.set_state(job_id, "submitted", cups_job_id=cups_id, attempts=attempt)
            outcome, reason = self._wait_for_job(cups_id)
            if outcome == "completed":
                return
            try:
                self.cups.cancel_job(cups_id)
            except Exception:
                pass
            if outcome == "timeout" and attempt == 1:
                log.warning("job %s timed out; restarting the print queue and retrying once", job_id)
                try:
                    self.cups.restart_queue()
                except Exception:
                    pass
                st = self.current_printer_status()
                if not st.healthy:
                    raise JobError(f"Printer problem: {st.describe()}", printer_fault=True)
                continue
            raise JobError(reason or "Printing failed", printer_fault=True)

    def _wait_for_job(self, cups_id: int) -> tuple[str, str | None]:
        deadline = self.clock() + self.cfg.print_timeout_seconds
        unhealthy_since: float | None = None
        stop_deadline: float | None = None
        while True:
            self.notifier.watchdog()
            now = self.clock()
            if self.stop.is_set():
                stop_deadline = stop_deadline or now + self.cfg.shutdown_grace_seconds
                if now > stop_deadline:
                    raise ShutdownAbort()
            try:
                state = self.cups.job_state(cups_id)
            except Exception:
                state = cc.UNKNOWN
            if state == cc.COMPLETED:
                return "completed", None
            if state in (cc.CANCELED, cc.ABORTED):
                return "failed", f"The print job was {state} by CUPS"
            st = self.current_printer_status()
            if not st.healthy or state == cc.STOPPED:
                unhealthy_since = unhealthy_since if unhealthy_since is not None else now
                if now - unhealthy_since >= self.cfg.fault_grace_seconds:
                    return "failed", f"Printer problem: {st.describe()}"
            else:
                unhealthy_since = None
            if now >= deadline:
                return "timeout", "The print job timed out"
            time.sleep(min(self.cfg.cups_poll_seconds, max(0.01, deadline - now)))

    # ---------------------------------------------------------------- reporting
    def flush_reports(self, force: bool = False) -> None:
        """Send final statuses to the server. Retried (with backoff) until acknowledged."""
        if not force and self.clock() < self._next_report_at:
            return
        for rep in self.db.pending_reports():
            try:
                self.api.report_status(rep.job_id, rep.status, rep.error)
            except Unauthorized:
                self._schedule_report_retry(long=True)
                return
            except ApiError as e:
                if e.retryable:
                    self.db.bump_report(rep.job_id)
                    self._schedule_report_retry()
                    rl_log(log, logging.WARNING, "report-retry", f"could not report job {rep.job_id} yet: {e}; will retry")
                    return
                log.warning("server refused the %s report for job %s (%s); treating it as done", rep.status, rep.job_id, e)
            self.db.ack_report(rep.job_id)
            self._report_backoff.reset()

    def _schedule_report_retry(self, long: bool = False) -> None:
        delay = self.cfg.unauthorized_backoff_seconds if long else self._report_backoff.next_delay()
        self._next_report_at = self.clock() + delay
