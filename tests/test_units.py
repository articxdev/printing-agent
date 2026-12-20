import json
import logging
import os
import stat
import tempfile
import unittest

from printkiosk import cups_client as cc
from printkiosk.api_client import ApiClient, ApiError, Unauthorized
from printkiosk.backoff import Backoff
from printkiosk.config import ConfigError, build_config, load_config, permission_problems
from printkiosk.devtools.mock_api import TOKEN, MockApi
from printkiosk.logutil import RedactFilter
from printkiosk.securefile import secure_delete
from printkiosk.state_db import StateDb

GOOD = {"api_base_url": "https://api.example.com/", "kiosk_token": "x" * 32, "printer_name": "HP"}


class ConfigTests(unittest.TestCase):
    def test_valid_defaults(self):
        c = build_config(dict(GOOD))
        self.assertEqual(c.api_base_url, "https://api.example.com")
        self.assertEqual((c.poll_interval_seconds, c.heartbeat_seconds, c.print_timeout_seconds, c.max_file_mb), (5, 30, 300, 20))

    def test_missing_required(self):
        for key in GOOD:
            bad = dict(GOOD)
            del bad[key]
            with self.assertRaises(ConfigError, msg=key):
                build_config(bad)

    def test_http_needs_explicit_dev_flag(self):
        with self.assertRaises(ConfigError):
            build_config({**GOOD, "api_base_url": "http://api.example.com"})
        build_config({**GOOD, "api_base_url": "http://127.0.0.1:8000", "allow_insecure_http": True})

    def test_bad_values(self):
        for over in ({"kiosk_token": "short"}, {"poll_interval_seconds": 0}, {"max_file_mb": 500},
                     {"unknown_setting": 1}, {"cups_backend": "magic"}, {"options": {"color": {"option": "x"}}}):
            with self.assertRaises(ConfigError, msg=str(over)):
                build_config({**GOOD, **over})

    def test_load_errors(self):
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/config.json")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write("{not json")
        try:
            with self.assertRaises(ConfigError):
                load_config(fh.name)
        finally:
            os.unlink(fh.name)

    def test_permission_check(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(GOOD, fh)
        try:
            os.chmod(fh.name, 0o644)
            self.assertTrue(permission_problems(fh.name))
            os.chmod(fh.name, 0o640)
            self.assertFalse(permission_problems(fh.name))
        finally:
            os.unlink(fh.name)


class PrinterStatusTests(unittest.TestCase):
    def test_idle_is_healthy(self):
        s = cc.map_printer_status(3, ["none"])
        self.assertEqual((s.state, s.paper, s.healthy), ("idle", "unknown", True))

    def test_printing_is_healthy(self):
        self.assertTrue(cc.map_printer_status(4, []).healthy)

    def test_jam(self):
        s = cc.map_printer_status(5, ["media-jam-error"])
        self.assertEqual((s.state, s.paper, s.healthy), ("error", "jam", False))

    def test_paper_empty_even_as_warning(self):
        s = cc.map_printer_status(3, ["media-empty-warning"])
        self.assertEqual((s.paper, s.healthy), ("empty", False))

    def test_low_toner_is_only_a_warning(self):
        self.assertTrue(cc.map_printer_status(3, ["toner-low-warning"]).healthy)

    def test_offline(self):
        s = cc.map_printer_status(5, ["offline-report"])
        self.assertEqual((s.state, s.healthy), ("offline", False))

    def test_stopped_without_reason_is_unhealthy(self):
        s = cc.map_printer_status(5, [])
        self.assertEqual((s.state, s.healthy), ("stopped", False))

    def test_ink_levels_ignore_unknown(self):
        s = cc.map_printer_status(3, [], ["Black", "Cyan", "Magenta"], [75, -1, -3])
        self.assertEqual(s.ink, {"Black": 75})

    def test_reasons_as_string(self):
        self.assertFalse(cc.map_printer_status(3, "door-open-error").healthy)


class OptionsTests(unittest.TestCase):
    MAP = {"copies": "copies", "page_ranges": "page-ranges", "color": {"option": "ColorModel", "color": "RGB", "mono": "Gray"}}

    def test_mapping(self):
        o = cc.build_cups_options(self.MAP, {"media": "A4"}, 3, True, "1-2, 5")
        self.assertEqual(o, {"media": "A4", "copies": "3", "ColorModel": "RGB", "page-ranges": "1-2,5"})
        self.assertEqual(cc.build_cups_options(self.MAP, {}, 1, False, "")["ColorModel"], "Gray")
        self.assertNotIn("page-ranges", cc.build_cups_options(self.MAP, {}, 1, False, ""))

    def test_page_range_validation(self):
        for ok in ("", "1", "1-3,5", "1 - 3"):
            self.assertTrue(cc.valid_page_range(ok), ok)
        for bad in ("a", "1;2", "-1", "1-3\nrm", "$(x)", "9" * 101):
            self.assertFalse(cc.valid_page_range(bad), bad)


class BackoffTests(unittest.TestCase):
    def test_grows_with_jitter_and_caps(self):
        b = Backoff(1, 10)
        delays = [b.next_delay() for _ in range(8)]
        for i, d in enumerate(delays):
            exp = min(10, 2 ** i)
            self.assertTrue(exp / 2 <= d <= exp, (i, d))
        self.assertLessEqual(max(delays), 10)

    def test_reset(self):
        b = Backoff(1, 100)
        for _ in range(5):
            b.next_delay()
        b.reset()
        self.assertLessEqual(b.next_delay(), 1)


class StateDbTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.db = StateDb(os.path.join(self.d.name, "s.db"))

    def tearDown(self):
        self.db.close()
        self.d.cleanup()

    def test_lifecycle(self):
        self.db.start_job(1, "PK1")
        self.assertEqual(self.db.get_job(1).state, "started")
        self.db.set_state(1, "submitted", cups_job_id=42, attempts=1)
        j = self.db.get_job(1)
        self.assertEqual((j.state, j.cups_job_id, j.attempts), ("submitted", 42, 1))
        self.assertEqual([x.job_id for x in self.db.unfinished_jobs()], [1])
        self.db.set_state(1, "printed")
        self.db.enqueue_report(1, "DONE")
        self.assertEqual([(r.job_id, r.status) for r in self.db.pending_reports()], [(1, "DONE")])
        self.db.ack_report(1)
        self.assertEqual(self.db.get_job(1).state, "reported")
        self.assertEqual(self.db.pending_reports(), [])
        self.assertEqual(self.db.unfinished_jobs(), [])

    def test_survives_reopen(self):
        self.db.start_job(5, "PK5")
        self.db.set_state(5, "printed")
        path = os.path.join(self.d.name, "s.db")
        db2 = StateDb(path)
        self.assertEqual(db2.get_job(5).state, "printed")
        db2.close()


class SecureFileTests(unittest.TestCase):
    def test_deletes_and_never_raises(self):
        with tempfile.NamedTemporaryFile(delete=False) as fh:
            fh.write(b"secret" * 1000)
        secure_delete(fh.name)
        self.assertFalse(os.path.exists(fh.name))
        secure_delete(fh.name)  # already gone: no error


class LogRedactionTests(unittest.TestCase):
    def test_token_and_signed_url_redacted(self):
        f = RedactFilter(["supersecret-token"])
        rec = logging.LogRecord("x", logging.INFO, "", 0, "tok supersecret-token url https://a.b/c/d.pdf?token=abc123 Bearer abc.def", (), None)
        f.filter(rec)
        msg = rec.getMessage()
        self.assertNotIn("supersecret-token", msg)
        self.assertNotIn("abc123", msg)
        self.assertNotIn("abc.def", msg)


class ApiClientTests(unittest.TestCase):
    def setUp(self):
        self.srv = MockApi().start()
        self.api = ApiClient(self.srv.base_url, TOKEN, 3)

    def tearDown(self):
        self.srv.stop()

    def test_heartbeat_and_no_job(self):
        self.assertTrue(self.api.heartbeat({"printer_state": "idle"})["ok"])
        self.assertIsNone(self.api.next_job())                        # 204

    def test_wrong_token(self):
        bad = ApiClient(self.srv.base_url, "wrong-token-wrong-token", 3)
        with self.assertRaises(Unauthorized):
            bad.heartbeat({})

    def test_5xx_is_retryable_4xx_is_not(self):
        self.srv.fail_status_calls = 1
        with self.assertRaises(ApiError) as cm:
            self.api.report_status(1, "DONE")
        self.assertTrue(cm.exception.retryable)
        self.srv.reject_status_with = 409
        with self.assertRaises(ApiError) as cm:
            self.api.report_status(1, "DONE")
        self.assertFalse(cm.exception.retryable)

    def test_network_error_is_retryable(self):
        self.srv.stop()
        with self.assertRaises(ApiError) as cm:
            self.api.heartbeat({})
        self.assertTrue(cm.exception.retryable)


if __name__ == "__main__":
    unittest.main()
