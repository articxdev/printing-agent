"""A tiny mock of the kiosk backend for offline testing.

   PRINTKIOSK_DEV=1 python -m printkiosk.devtools.mock_api --port 8099
then point config.json at http://127.0.0.1:8099 with "allow_insecure_http": true.
"""
from __future__ import annotations

import argparse
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "dev-kiosk-token-0123456789abcdef"


class MockApi:
    def __init__(self, token: str = TOKEN):
        self.token = token
        self.jobs: list[dict] = []             # queued jobs to hand out
        self.files: dict[str, bytes] = {}      # name -> bytes served under /files/<name>
        self.file_headers: dict[str, dict] = {}
        self.heartbeats: list[dict] = []
        self.statuses: list[tuple] = []        # (job_id, status, error)
        self.fail_status_calls = 0             # answer the next N status calls with 503
        self.reject_status_with: int | None = None
        self.unauthorized = False
        self.file_status: dict[str, int] = {}  # name -> forced HTTP status
        self.lock = threading.Lock()
        self.server: ThreadingHTTPServer | None = None
        self.port = 0

    # ---- helpers --------------------------------------------------------
    def add_job(self, job_id: int, pdf: bytes | None, name: str | None = None, **kw) -> dict:
        name = name or f"f{job_id}.pdf"
        if pdf is not None:
            self.files[name] = pdf
        job = {"job_id": job_id, "order_id": f"PK{job_id}", "download_url": f"{self.base_url}/files/{name}?token=secret-signed-token",
               "copies": 1, "color": False, "page_range": ""}
        job.update(kw)
        self.jobs.append(job)
        return job

    def statuses_for(self, job_id: int) -> list[str]:
        return [s for j, s, _ in self.statuses if j == job_id]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # ---- server ---------------------------------------------------------
    def start(self, port: int = 0) -> "MockApi":
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def _send(self, code, body=None, headers=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _auth(self) -> bool:
                if api.unauthorized or self.headers.get("Authorization") != f"Bearer {api.token}":
                    self._send(401, {"detail": {"code": "kiosk_unauthorized"}})
                    return False
                return True

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/livez":
                    return self._send(200, {"ok": True})
                if path.startswith("/files/"):
                    name = path[len("/files/"):]
                    if name in api.file_status:
                        return self._send(api.file_status[name], {"error": "forced"})
                    if name not in api.files:
                        return self._send(404, {"error": "not found"})
                    data = api.files[name]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Length", str(api.file_headers.get(name, {}).get("length", len(data))))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if path == "/kiosk/jobs/next":
                    if not self._auth():
                        return
                    with api.lock:
                        if not api.jobs:
                            self.send_response(204)
                            self.end_headers()
                            return
                        return self._send(200, api.jobs.pop(0))
                self._send(404, {"error": "no such route"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not self._auth():
                    return
                if self.path == "/kiosk/heartbeat":
                    with api.lock:
                        api.heartbeats.append(body)
                    return self._send(200, {"ok": True, "server_time": datetime.now(timezone.utc).isoformat()})
                if self.path.startswith("/kiosk/jobs/") and self.path.endswith("/status"):
                    with api.lock:
                        if api.fail_status_calls > 0:
                            api.fail_status_calls -= 1
                            return self._send(503, {"detail": "unavailable"})
                        if api.reject_status_with:
                            return self._send(api.reject_status_with, {"detail": {"code": "invalid_state"}})
                        job_id = int(self.path.split("/")[3])
                        api.statuses.append((job_id, body.get("status"), body.get("error")))
                    return self._send(200, {"ok": True})
                self._send(404, {"error": "no such route"})

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    a = ap.parse_args()
    m = MockApi().start(a.port)
    print(f"Mock API on {m.base_url}  token={TOKEN}")
    threading.Event().wait()
