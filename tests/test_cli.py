import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest

from helpers import PDF, wait_for
from printkiosk.devtools.mock_api import TOKEN, MockApi

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def write_config(tmp, base_url, token=TOKEN, **extra):
    cfg = {"api_base_url": base_url, "kiosk_token": token, "printer_name": "FakePrinter", "state_dir": tmp,
           "allow_insecure_http": True, "cups_backend": "fake", "poll_interval_seconds": 0.1,
           "heartbeat_seconds": 0.2, "print_timeout_seconds": 5, "cups_poll_seconds": 0.05}
    cfg.update(extra)
    path = os.path.join(tmp, "config.json")
    with open(path, "w") as fh:
        json.dump(cfg, fh)
    os.chmod(path, 0o640)
    return path


def run(args, env_extra=None, **kw):
    env = dict(os.environ, PRINTKIOSK_DEV="1", PYTHONPATH=ROOT)
    env.update(env_extra or {})
    return subprocess.run([sys.executable, "-m", "printkiosk", *args], capture_output=True, text=True, env=env, cwd=ROOT, **kw)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.srv = MockApi().start()

    def tearDown(self):
        self.srv.stop()
        self.tmp.cleanup()

    def test_version(self):
        p = run(["--version"])
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "1.0.0"))

    def test_missing_config_exits_2_with_clear_message(self):
        p = run(["--config", "/nonexistent.json"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("CONFIG ERROR", p.stderr)

    def test_selftest_passes(self):
        cfg = write_config(self.tmp.name, self.srv.base_url)
        p = run(["--config", cfg, "--selftest", "--print-test-page"], timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("ALL CHECKS PASSED", p.stdout)
        for name in ("config valid", "kiosk token accepted", "clock in sync", "printer healthy", "test page printed"):
            self.assertIn(name, p.stdout)

    def test_selftest_fails_with_wrong_token(self):
        cfg = write_config(self.tmp.name, self.srv.base_url, token="wrong-token-wrong-token-1234")
        p = run(["--config", cfg, "--selftest"], timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertRegex(p.stdout, r"FAIL\s+kiosk token accepted")

    def test_selftest_flags_world_readable_config(self):
        cfg = write_config(self.tmp.name, self.srv.base_url)
        os.chmod(cfg, 0o644)
        p = run(["--config", cfg, "--selftest"], timeout=60)
        self.assertRegex(p.stdout, r"FAIL\s+config file permissions")

    def test_fake_backend_refused_without_dev_flag(self):
        cfg = write_config(self.tmp.name, self.srv.base_url)
        p = run(["--config", cfg], env_extra={"PRINTKIOSK_DEV": "0"}, timeout=30)
        self.assertEqual(p.returncode, 3)

    def test_service_prints_a_job_then_exits_cleanly_on_sigterm(self):
        cfg = write_config(self.tmp.name, self.srv.base_url)
        self.srv.add_job(1, PDF, copies=2)
        env = dict(os.environ, PRINTKIOSK_DEV="1", PYTHONPATH=ROOT)
        proc = subprocess.Popen([sys.executable, "-m", "printkiosk", "--config", cfg], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, env=env, cwd=ROOT)
        try:
            self.assertTrue(wait_for(lambda: self.srv.statuses_for(1)[-1:] == ["DONE"], timeout=15))
            self.assertGreater(len(self.srv.heartbeats), 0)
        finally:
            proc.send_signal(signal.SIGTERM)
            out, _ = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, out)
        self.assertNotIn(TOKEN, out)                      # token never logged
        self.assertNotIn("secret-signed-token", out)       # signed URL query never logged
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "tmp")), [])


if __name__ == "__main__":
    unittest.main()
