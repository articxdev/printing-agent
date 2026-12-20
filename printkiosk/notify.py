"""Minimal systemd sd_notify (READY / WATCHDOG) using only the standard library."""
from __future__ import annotations

import os
import socket


class Notifier:
    def __init__(self):
        self.addr = os.environ.get("NOTIFY_SOCKET")

    def _send(self, msg: str) -> None:
        if not self.addr:
            return
        addr = self.addr
        if addr.startswith("@"):
            addr = "\0" + addr[1:]
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.connect(addr)
                s.sendall(msg.encode())
        except OSError:
            pass

    def ready(self) -> None:
        self._send("READY=1")

    def watchdog(self) -> None:
        self._send("WATCHDOG=1")

    def stopping(self) -> None:
        self._send("STOPPING=1")


class NullNotifier(Notifier):
    def __init__(self):
        self.addr = None
