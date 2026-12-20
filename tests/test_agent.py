import os
import threading
import unittest

from helpers import PDF, Env, wait_for  # noqa: E402  (tests dir is on sys.path via run_tests.sh / discover -t tests)


class AgentJobTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()

    def run_job(self, **kw):
        self.e.srv.add_job(1, kw.pop("pdf", PDF), **kw)
        self.e.agent.handle_job(self.e.api.next_job())

    def test_success_prints_with_options_reports_done_and_cleans_up(self):
        self.run_job(copies=2, color=True, page_range="1-3,5")
        self.assertEqual(len(self.e.cups.printed), 1)
        opts = self.e.cups.printed[0]["options"]
        self.assertEqual((opts["copies"], opts["print-color-mode"], opts["page-ranges"]), ("2", "color", "1-3,5"))
        self.assertEqual(self.e.cups.submitted_files[0], PDF)
        self.assertEqual(self.e.srv.statuses_for(1), ["PRINTING", "DONE"])
        self.assertEqual(self.e.tmp_files(), [])                     # customer file deleted
        self.assertEqual(self.e.db.get_job(1).state, "reported")
        self.assertEqual(self.e.db.pending_reports(), [])
        self.assertNotIn("a.pdf", self.e.cups.printed[0]["title"])   # no customer file names

    def test_black_and_white_uses_monochrome(self):
        self.run_job(color=False)
        self.assertEqual(self.e.cups.printed[0]["options"]["print-color-mode"], "monochrome")

    def test_not_a_pdf_fails_without_printing_and_does_not_pause_kiosk(self):
        self.run_job(pdf=b"GIF89a not a pdf")
        self.assertEqual(self.e.cups.printed, [])
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")
        self.assertIn("not a valid PDF", self.e.srv.statuses[-1][2])
        self.e.agent.heartbeat_once()
        self.assertTrue(self.e.agent.gate.can_take_jobs())           # not a printer fault

    def test_oversized_file_rejected(self):
        self.run_job(pdf=b"%PDF-" + b"x" * (1024 * 1024 + 10))       # max_file_mb = 1
        self.assertEqual(self.e.cups.printed, [])
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")
        self.assertEqual(self.e.tmp_files(), [])

    def test_content_length_over_cap_rejected_before_download(self):
        self.e.srv.add_job(1, PDF)
        self.e.srv.file_headers["f1.pdf"] = {"length": 50 * 1024 * 1024}
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(self.e.cups.printed, [])
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")

    def test_expired_signed_url_fails(self):
        self.e.srv.add_job(1, None)                                   # file missing -> 404
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(self.e.cups.printed, [])
        self.assertIn("Could not download", self.e.srv.statuses[-1][2])

    def test_server_error_on_download_is_retried_then_fails(self):
        self.e.srv.add_job(1, PDF)
        self.e.srv.file_status["f1.pdf"] = 503
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")

    def test_invalid_job_fields_rejected(self):
        self.run_job(copies=99)
        self.assertIn("copies", self.e.srv.statuses[-1][2])
        self.e.srv.add_job(2, PDF, page_range="1;rm -rf /")
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertIn("page range", self.e.srv.statuses[-1][2])
        self.assertEqual(self.e.cups.printed, [])

    def test_malformed_job_is_ignored(self):
        self.e.agent.handle_job({"nonsense": True})
        self.assertEqual(self.e.cups.printed, [])


class TimeoutAndFaultTests(unittest.TestCase):
    def tearDown(self):
        self.e.close()

    def test_timeout_then_one_retry_succeeds(self):
        self.e = Env("hang_once")
        self.e.srv.add_job(1, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(len(self.e.cups.printed), 2)                 # exactly one retry
        self.assertEqual(len(self.e.cups.cancelled), 1)
        self.assertEqual(self.e.cups.restarts, 1)
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "DONE")

    def test_timeout_twice_reports_failed_and_pauses_until_three_healthy_heartbeats(self):
        self.e = Env("hang")
        self.e.srv.add_job(1, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(len(self.e.cups.printed), 2)                 # never more than one retry
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")
        self.assertFalse(self.e.agent.gate.can_take_jobs())
        self.e.agent.heartbeat_once()
        self.e.agent.heartbeat_once()
        self.assertFalse(self.e.agent.gate.can_take_jobs())           # only 2 healthy heartbeats
        self.e.agent.heartbeat_once()
        self.assertTrue(self.e.agent.gate.can_take_jobs())            # 3rd one resumes

    def test_printer_error_during_job_fails_fast_without_retry(self):
        self.e = Env("hang")
        self.e.cups.set_fault("media-jam-error")
        self.e.srv.add_job(1, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(len(self.e.cups.printed), 1)                 # no retry on a printer error
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")
        self.assertIn("jam", self.e.srv.statuses[-1][2])
        self.assertFalse(self.e.agent.gate.can_take_jobs())
        self.e.agent.heartbeat_once()
        self.assertEqual(self.e.srv.heartbeats[-1]["paper_state"], "jam")
        self.assertEqual(self.e.srv.heartbeats[-1]["printer_state"], "error")
        self.e.cups.clear_fault()
        for _ in range(3):
            self.e.agent.heartbeat_once()
        self.assertTrue(self.e.agent.gate.can_take_jobs())

    def test_cups_aborting_the_job_fails(self):
        self.e = Env("abort")
        self.e.srv.add_job(1, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(self.e.srv.statuses_for(1)[-1], "FAILED")
        self.assertEqual(len(self.e.cups.printed), 1)

    def test_cups_down_is_reported_as_offline_and_blocks_jobs(self):
        self.e = Env()
        self.e.cups.down = True
        self.assertEqual(self.e.agent.heartbeat_once(), "ok")
        self.assertEqual(self.e.srv.heartbeats[-1]["printer_state"], "offline")
        self.assertFalse(self.e.agent.gate.can_take_jobs())

    def test_agent_does_not_take_jobs_while_printer_is_unhealthy(self):
        self.e = Env()
        self.e.cups.set_fault("media-empty-error")
        self.e.srv.add_job(1, PDF)
        t = threading.Thread(target=self.e.agent.run, daemon=True)
        t.start()
        self.assertFalse(wait_for(lambda: len(self.e.srv.jobs) == 0, timeout=0.6))   # job untouched
        self.e.cups.clear_fault()
        self.assertTrue(wait_for(lambda: self.e.srv.statuses_for(1)[-1:] == ["DONE"], timeout=5))
        self.e.agent.stop.set()
        t.join(5)
        self.assertFalse(t.is_alive())


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()

    def test_unreachable_server_keeps_report_and_retries_without_reprinting(self):
        self.e.srv.fail_status_calls = 3                              # PRINTING + first DONE attempts fail
        self.e.srv.add_job(1, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual([r.status for r in self.e.db.pending_reports()], ["DONE"])
        self.assertEqual(len(self.e.cups.printed), 1)
        self.e.srv.fail_status_calls = 0
        self.e.agent.flush_reports(force=True)
        self.assertEqual(self.e.srv.statuses_for(1), ["DONE"])
        self.assertEqual(self.e.db.pending_reports(), [])
        self.assertEqual(len(self.e.cups.printed), 1)                 # still exactly one print

    def test_server_rejecting_a_report_does_not_loop_forever(self):
        self.e.srv.reject_status_with = 409
        self.e.srv.add_job(1, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(self.e.db.pending_reports(), [])

    def test_unauthorized_heartbeat_does_not_crash(self):
        self.e.srv.unauthorized = True
        self.assertEqual(self.e.agent.heartbeat_once(), "unauthorized")

    def test_heartbeat_payload(self):
        self.assertEqual(self.e.agent.heartbeat_once(), "ok")
        hb = self.e.srv.heartbeats[-1]
        self.assertEqual(hb["printer_state"], "idle")
        self.assertEqual(hb["ink_levels"], {"Black": 80})
        self.assertEqual(hb["agent_version"], "1.0.0")
        self.assertIn("disk_free_mb", hb)


class CrashRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()

    def test_printed_but_unreported_job_is_re_reported_never_reprinted(self):
        self.e.db.start_job(7, "PK7")
        self.e.db.set_state(7, "printed")                             # crashed right after printing
        agent = self.e.new_agent()
        agent.flush_reports(force=True)
        self.assertEqual(self.e.srv.statuses_for(7), ["DONE"])
        self.assertEqual(self.e.cups.printed, [])

    def test_job_redelivered_after_restart_is_not_printed_again(self):
        self.e.db.start_job(7, "PK7")
        self.e.db.set_state(7, "printed")
        self.e.srv.add_job(7, PDF)
        self.e.agent.handle_job(self.e.api.next_job())
        self.assertEqual(self.e.cups.printed, [])
        self.assertEqual(self.e.srv.statuses_for(7), ["DONE"])

    def test_submitted_job_with_unknown_outcome_is_failed_not_reprinted(self):
        self.e.db.start_job(8, "PK8")
        self.e.db.set_state(8, "submitted", cups_job_id=555)          # CUPS has no record of 555
        agent = self.e.new_agent()
        agent.flush_reports(force=True)
        self.assertEqual(self.e.srv.statuses_for(8), ["FAILED"])
        self.assertIn("restarted", self.e.srv.statuses[-1][2])
        self.assertEqual(self.e.cups.printed, [])

    def test_submitted_job_that_actually_completed_is_reported_done(self):
        self.e.cups._polls[900] = 5                                   # CUPS says: completed
        self.e.db.start_job(9, "PK9")
        self.e.db.set_state(9, "submitted", cups_job_id=900)
        agent = self.e.new_agent()
        agent.flush_reports(force=True)
        self.assertEqual(self.e.srv.statuses_for(9), ["DONE"])

    def test_submitted_job_still_in_cups_is_cancelled_and_failed(self):
        e = Env("hang")
        try:
            e.cups._polls[901] = 0                                    # still processing
            e.db.start_job(10, "PK10")
            e.db.set_state(10, "submitted", cups_job_id=901)
            agent = e.new_agent()
            agent.flush_reports(force=True)
            self.assertEqual(e.cups.cancelled, [901])
            self.assertEqual(e.srv.statuses_for(10), ["FAILED"])
        finally:
            e.close()

    def test_leftover_customer_files_are_deleted_at_startup(self):
        p = os.path.join(self.e.tmp.name, "tmp", "job_99.pdf")
        with open(p, "wb") as fh:
            fh.write(PDF)
        self.e.new_agent()
        self.assertEqual(self.e.tmp_files(), [])


class FullLoopTests(unittest.TestCase):
    def test_run_loop_prints_several_jobs_then_stops_cleanly(self):
        e = Env()
        try:
            for i in (1, 2, 3):
                e.srv.add_job(i, PDF)
            t = threading.Thread(target=e.agent.run, daemon=True)
            t.start()
            self.assertTrue(wait_for(lambda: all(e.srv.statuses_for(i)[-1:] == ["DONE"] for i in (1, 2, 3)), timeout=10))
            self.assertEqual([p["title"] for p in e.cups.printed], ["order-PK1", "order-PK2", "order-PK3"])  # in order, once each
            self.assertGreater(len(e.srv.heartbeats), 0)
            e.agent.stop.set()
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(e.tmp_files(), [])
        finally:
            e.close()

    def test_loop_survives_server_outage(self):
        e = Env()
        try:
            e.srv.stop()                                              # server goes away
            t = threading.Thread(target=e.agent.run, daemon=True)
            t.start()
            import time
            time.sleep(0.5)
            self.assertTrue(t.is_alive())                             # did not crash
            e.agent.stop.set()
            t.join(8)
            self.assertFalse(t.is_alive())
        finally:
            e.tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
