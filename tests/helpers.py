import os
import tempfile
import time

from printkiosk.api_client import ApiClient
from printkiosk.config import Config
from printkiosk.devtools.fake_cups import FakeCups
from printkiosk.devtools.mock_api import TOKEN, MockApi
from printkiosk.job_runner import Agent
from printkiosk.state_db import StateDb

PDF = b"%PDF-1.4\n%fake test pdf\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class Env:
    """A real mock HTTP server + fake CUPS + real SQLite state, wired into a real Agent."""

    def __init__(self, scenario="ok", **cfg_over):
        self.tmp = tempfile.TemporaryDirectory()
        self.srv = MockApi().start()
        values = dict(
            api_base_url=self.srv.base_url, kiosk_token=TOKEN, printer_name="TestPrinter", state_dir=self.tmp.name,
            allow_insecure_http=True, poll_interval_seconds=0.05, heartbeat_seconds=0.05, print_timeout_seconds=0.4,
            cups_poll_seconds=0.02, fault_grace_seconds=0.1, download_retries=2, download_retry_base_seconds=0.01,
            report_retry_base_seconds=0.01, max_file_mb=1, shutdown_grace_seconds=0.3, unauthorized_backoff_seconds=0.2,
        )
        values.update(cfg_over)
        self.cfg = Config(**values)
        self.db = StateDb(os.path.join(self.tmp.name, "state.db"))
        self.cups = FakeCups(scenario)
        self.api = ApiClient(self.cfg.api_base_url, self.cfg.kiosk_token, 5)
        self.agent = Agent(self.cfg, self.api, self.cups, self.db)
        self.agent.prepare()

    def new_agent(self):
        """Simulate a restart: new Agent object, same disk state."""
        a = Agent(self.cfg, self.api, self.cups, self.db)
        a.prepare()
        return a

    def tmp_files(self):
        return os.listdir(os.path.join(self.tmp.name, "tmp"))

    def close(self):
        self.agent.stop.set()
        self.srv.stop()
        self.db.close()
        self.tmp.cleanup()


def wait_for(cond, timeout=5.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False
