"""Local SQLite state so a crash or reboot can never cause a duplicate print."""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass

# job states: started -> submitted -> printed -> reported      (or failed -> reported)
UNFINISHED = ("started", "submitted", "printed", "failed")


@dataclass
class JobRow:
    job_id: int
    order_id: str
    state: str
    cups_job_id: int | None
    attempts: int
    error: str | None


@dataclass
class ReportRow:
    job_id: int
    status: str
    error: str | None
    attempts: int


class StateDb:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs(
                    job_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, state TEXT NOT NULL,
                    cups_job_id INTEGER, attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS reports(
                    job_id INTEGER PRIMARY KEY, status TEXT NOT NULL, error TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
                """
            )

    # ---- jobs -----------------------------------------------------------
    def get_job(self, job_id: int) -> JobRow | None:
        with self.lock:
            r = self.conn.execute(
                "SELECT job_id, order_id, state, cups_job_id, attempts, error FROM jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        return JobRow(*r) if r else None

    def start_job(self, job_id: int, order_id: str) -> None:
        now = time.time()
        with self.lock:
            self.conn.execute(
                "INSERT INTO jobs(job_id, order_id, state, created_at, updated_at) VALUES(?,?,?,?,?)",
                (job_id, order_id, "started", now, now),
            )

    def set_state(self, job_id: int, state: str, cups_job_id: int | None = None, attempts: int | None = None, error: str | None = None) -> None:
        sets, vals = ["state=?", "updated_at=?"], [state, time.time()]
        if cups_job_id is not None:
            sets.append("cups_job_id=?"); vals.append(cups_job_id)
        if attempts is not None:
            sets.append("attempts=?"); vals.append(attempts)
        if error is not None:
            sets.append("error=?"); vals.append(error[:500])
        vals.append(job_id)
        with self.lock:
            self.conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE job_id=?", vals)

    def unfinished_jobs(self) -> list[JobRow]:
        q = ",".join("?" * len(UNFINISHED))
        with self.lock:
            rows = self.conn.execute(
                f"SELECT job_id, order_id, state, cups_job_id, attempts, error FROM jobs WHERE state IN ({q}) ORDER BY job_id",
                UNFINISHED,
            ).fetchall()
        return [JobRow(*r) for r in rows]

    # ---- reports --------------------------------------------------------
    def enqueue_report(self, job_id: int, status: str, error: str | None = None) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO reports(job_id, status, error, attempts, created_at) VALUES(?,?,?,0,?)",
                (job_id, status, (error or None) and error[:500], time.time()),
            )

    def pending_reports(self) -> list[ReportRow]:
        with self.lock:
            rows = self.conn.execute("SELECT job_id, status, error, attempts FROM reports ORDER BY created_at, job_id").fetchall()
        return [ReportRow(*r) for r in rows]

    def bump_report(self, job_id: int) -> None:
        with self.lock:
            self.conn.execute("UPDATE reports SET attempts = attempts + 1 WHERE job_id=?", (job_id,))

    def ack_report(self, job_id: int) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM reports WHERE job_id=?", (job_id,))
            self.conn.execute("UPDATE jobs SET state='reported', updated_at=? WHERE job_id=?", (time.time(), job_id))

    def prune(self, days: int = 30) -> None:
        cutoff = time.time() - days * 86400
        with self.lock:
            self.conn.execute("DELETE FROM jobs WHERE state='reported' AND updated_at < ?", (cutoff,))

    def close(self) -> None:
        with self.lock:
            self.conn.close()
