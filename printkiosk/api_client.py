"""HTTPS client for the kiosk API (standard library only). Outbound connections only."""
from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request

from printkiosk import __version__


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class Unauthorized(ApiError):
    def __init__(self):
        super().__init__("kiosk token rejected (401)", status=401, retryable=False)


class DownloadError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


_NETWORK_ERRORS = (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError, OSError)
_UA = f"printkiosk-agent/{__version__}"


class ApiClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0):
        self.base = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    # ---- low level ------------------------------------------------------
    def _request(self, method: str, path: str, body: dict | None = None, auth: bool = True):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"User-Agent": _UA, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status, raw = resp.status, resp.read(1_000_000)
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                raw = e.read(1_000_000)
            except OSError:
                raw = b""
        except _NETWORK_ERRORS as e:
            raise ApiError(f"network error: {e.__class__.__name__}", retryable=True) from None
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                parsed = None
        if status == 401:
            raise Unauthorized()
        if status >= 500 or status in (408, 429):
            raise ApiError(f"server returned {status}", status=status, retryable=True)
        if status >= 400:
            raise ApiError(f"server rejected the request ({status})", status=status, retryable=False)
        return status, parsed

    # ---- API ------------------------------------------------------------
    def get_public(self, path: str):
        return self._request("GET", path, auth=False)[1]

    def heartbeat(self, payload: dict) -> dict:
        return self._request("POST", "/kiosk/heartbeat", payload)[1] or {}

    def next_job(self) -> dict | None:
        status, body = self._request("GET", "/kiosk/jobs/next")
        if status == 204 or not body:
            return None
        return body

    def report_status(self, job_id: int, status: str, error: str | None = None) -> None:
        body: dict = {"status": status}
        if error:
            body["error"] = error[:500]
        self._request("POST", f"/kiosk/jobs/{int(job_id)}/status", body)


def download_file(url: str, dest_path: str, max_bytes: int, timeout: float = 90.0) -> int:
    """Stream a signed URL to disk with a hard size cap. Never logs the URL."""
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    written = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            length = resp.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > max_bytes:
                raise DownloadError("file is larger than the allowed size")
            fd = _open_private(dest_path)
            with fd:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise DownloadError("file is larger than the allowed size")
                    fd.write(chunk)
                fd.flush()
    except urllib.error.HTTPError as e:
        raise DownloadError(f"download failed ({e.code})", retryable=e.code >= 500 or e.code in (408, 429)) from None
    except DownloadError:
        raise
    except _NETWORK_ERRORS as e:
        raise DownloadError(f"download failed: {e.__class__.__name__}", retryable=True) from None
    return written


def _open_private(path: str):
    import os
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(fd, "wb")
