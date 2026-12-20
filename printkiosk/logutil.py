"""Logging to stdout (journald captures it). Secrets are redacted; repeated errors are rate-limited."""
from __future__ import annotations

import logging
import re
import sys
import time

_QUERY = re.compile(r"(https?://[^\s?]+)\?[^\s]*")
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+")


class RedactFilter(logging.Filter):
    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for s in self.secrets:
            msg = msg.replace(s, "[redacted]")
        msg = _QUERY.sub(r"\1?[redacted]", msg)  # signed URLs carry tokens in the query string
        msg = _BEARER.sub("Bearer [redacted]", msg)
        record.msg, record.args = msg, ()
        return True


def setup_logging(secrets: list[str], level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("level=%(levelname)s logger=%(name)s %(message)s"))
    handler.addFilter(RedactFilter(secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


_last: dict[str, list] = {}


def rl_log(logger: logging.Logger, level: int, key: str, msg: str, interval: float = 60.0) -> None:
    """Log the first occurrence, then at most once per `interval` seconds with a suppressed count."""
    now = time.monotonic()
    entry = _last.get(key)
    if entry is None or now - entry[0] >= interval:
        suppressed = entry[1] if entry else 0
        _last[key] = [now, 0]
        logger.log(level, msg + (f" (repeated {suppressed} more times)" if suppressed else ""))
    else:
        entry[1] += 1
