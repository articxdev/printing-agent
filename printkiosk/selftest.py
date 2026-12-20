"""`printkiosk-agent --selftest`: PASS/FAIL checks you run before starting the service."""
from __future__ import annotations

import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from printkiosk import __version__
from printkiosk.api_client import ApiClient, ApiError, Unauthorized
from printkiosk.config import Config, ConfigError, load_config, permission_problems
from printkiosk.cups_client import make_cups_client

ASSET = os.path.join(os.path.dirname(__file__), "assets", "testpage.pdf")


class Report:
    def __init__(self):
        self.failed = 0

    def line(self, status: str, name: str, detail: str = "") -> None:
        if status == "FAIL":
            self.failed += 1
        print(f"{status:<5} {name}" + (f": {detail}" if detail else ""), flush=True)


def run_selftest(config_path: str, print_test_page: bool = False) -> int:
    r = Report()
    print(f"printkiosk-agent {__version__} self test\n")

    # 1. config
    try:
        cfg = load_config(config_path)
        r.line("PASS", "config valid", config_path)
    except ConfigError as e:
        r.line("FAIL", "config valid", str(e))
        return 1
    problems = permission_problems(config_path)
    r.line("FAIL" if problems else "PASS", "config file permissions safe", "; ".join(problems))

    # 2. network
    host = urlparse(cfg.api_base_url).hostname or ""
    port = urlparse(cfg.api_base_url).port or (443 if cfg.api_base_url.startswith("https") else 80)
    try:
        socket.getaddrinfo(host, port)
        r.line("PASS", "DNS resolves", host)
    except OSError as e:
        r.line("FAIL", "DNS resolves", f"{host}: {e}")
    api = ApiClient(cfg.api_base_url, cfg.kiosk_token, cfg.request_timeout_seconds)
    try:
        api.get_public("/livez")
        r.line("PASS", "API reachable over HTTPS", cfg.api_base_url)
    except ApiError as e:
        r.line("FAIL", "API reachable over HTTPS", str(e))
    if cfg.api_base_url.startswith("https://"):
        try:
            ctx = ssl.create_default_context()
            with socket.create_connection((host, port), timeout=10) as sock, ctx.wrap_socket(sock, server_hostname=host) as tls:
                tls.getpeercert()
            r.line("PASS", "TLS certificate valid")
        except (OSError, ssl.SSLError) as e:
            r.line("FAIL", "TLS certificate valid", str(e))
    else:
        r.line("WARN", "TLS certificate valid", "skipped (plain http, development only)")

    # 3. token + clock skew (the heartbeat response carries the server time)
    try:
        resp = api.heartbeat({"printer_state": "unknown", "paper_state": "unknown", "agent_version": __version__})
        r.line("PASS", "kiosk token accepted")
        st = resp.get("server_time")
        if st:
            server = datetime.fromisoformat(st.replace("Z", "+00:00"))
            skew = abs((datetime.now(timezone.utc) - server).total_seconds())
            r.line("PASS" if skew < 60 else "FAIL", "clock in sync with server", f"skew {skew:.0f}s (TLS and signed URLs need a correct clock)")
        else:
            r.line("WARN", "clock in sync with server", "server did not send its time")
    except Unauthorized:
        r.line("FAIL", "kiosk token accepted", "401 - the token is wrong or was rotated")
    except (ApiError, ValueError) as e:
        r.line("FAIL", "kiosk token accepted", str(e))

    # 4. CUPS and the printer
    cups = None
    try:
        cups = make_cups_client(cfg.printer_name, cfg.cups_backend)
        r.line("PASS", "CUPS reachable", cups.__class__.__name__)
        if cups.printer_exists():
            r.line("PASS", "printer exists", cfg.printer_name)
            s = cups.printer_status()
            r.line("PASS" if s.healthy else "FAIL", "printer healthy and idle", s.describe())
        else:
            r.line("FAIL", "printer exists", f"'{cfg.printer_name}' not found. Check `lpstat -p`")
    except Exception as e:  # noqa: BLE001
        r.line("FAIL", "CUPS reachable", str(e))

    # 5. local resources
    tmp = os.path.join(cfg.state_dir, "tmp")
    try:
        os.makedirs(tmp, mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=tmp):
            pass
        r.line("PASS", "temp directory writable", tmp)
    except OSError as e:
        r.line("FAIL", "temp directory writable", f"{tmp}: {e}")
    try:
        import shutil
        free = shutil.disk_usage(cfg.state_dir).free // (1024 * 1024)
        r.line("PASS" if free >= 500 else "FAIL", "free disk space", f"{free} MB")
    except OSError as e:
        r.line("FAIL", "free disk space", str(e))

    # 6. optional test print (bundled file, never a customer file)
    if print_test_page and cups is not None:
        try:
            jid = cups.print_file(ASSET, "printkiosk-selftest", {})
            deadline = time.time() + 120
            state = "unknown"
            while time.time() < deadline:
                state = cups.job_state(jid)
                if state in ("completed", "canceled", "aborted"):
                    break
                time.sleep(2)
            r.line("PASS" if state == "completed" else "FAIL", "test page printed", f"job {jid} state={state}")
        except Exception as e:  # noqa: BLE001
            r.line("FAIL", "test page printed", str(e))

    print()
    print("RESULT: " + ("ALL CHECKS PASSED" if r.failed == 0 else f"{r.failed} CHECK(S) FAILED"))
    return 0 if r.failed == 0 else 1


def show_options(printer: str) -> int:
    """Print the options the printer supports so the mapping in config.json can be filled in."""
    try:
        p = subprocess.run(["lpoptions", "-p", printer, "-l"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"Could not run lpoptions: {e}", file=sys.stderr)
        return 1
    print(p.stdout or p.stderr)
    print("Look for the colour option (e.g. ColorModel, print-color-mode) and copy its name and values into\n"
          '"options" -> "color" in config.json. Page ranges and copies are usually "page-ranges" and "copies".')
    return p.returncode
