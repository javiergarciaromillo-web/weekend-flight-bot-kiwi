from datetime import date
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.report_delivery import deliver_current, load_current_report, main, publish_current, stage_email


class ReportDeliveryTests(unittest.TestCase):
    today = date(2026, 12, 8)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.private = Path(tmp.name) / "private.json"
        self.public = Path(tmp.name) / "report.json"
        self.report = {
            "schema_version": 3,
            "run_date": str(self.today),
            "pairs": [["2027-02-05", "2027-02-08"]],
            "flights": [],
            "decisions": [],
            "queries": [{"status": "filtered_empty"}],
        }
        self.public.write_text(json.dumps(self.report), encoding="utf-8")

    def test_valid_current_artifact(self):
        self.assertEqual(load_current_report(self.public, self.today), self.report)

    @patch("src.report_delivery.publish_current", return_value=False)
    def test_workflow_requires_actual_publication(self, publish):
        with patch("src.report_delivery.load_current_report", return_value=self.report), \
             patch("sys.argv", ["report_delivery", "publish", "--require-publication"]):
            with self.assertRaisesRegex(SystemExit, "did not take place"):
                main()
        publish.assert_called_once_with(self.report)

    def test_stale_artifact_rejected(self):
        with self.assertRaisesRegex(ValueError, "today"):
            load_current_report(self.public, date(2026, 12, 9))

    def test_bad_schema_or_queries_rejected(self):
        for invalid in (
            dict(self.report, schema_version=2),
            dict(self.report, queries=[{}]),
            dict(self.report, pairs=None),
        ):
            with self.subTest(invalid=invalid):
                self.public.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_current_report(self.public, self.today)

    def test_private_stage_atomic_and_not_public(self):
        stage_email(self.private, self.today, "private – 92,10 €")
        stage_email(self.private, self.today, "replacement – 92,10 €")
        self.assertEqual(self.private.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.private.read_text())["html"], "replacement – 92,10 €")
        self.assertNotIn("92,10", self.public.read_text())
        self.assertEqual(set(self.private.parent.iterdir()), {self.private, self.public})
        with self.assertRaises(ValueError):
            stage_email(Path.cwd() / "data/report/private.json", self.today, "never saved")

    @patch("src.report_delivery.send_email_html")
    def test_mismatched_private_report_never_sends(self, send):
        stage_email(self.private, date(2026, 12, 7), "older private email")
        with self.assertRaisesRegex(ValueError, "current report"):
            deliver_current(self.report, self.private)
        send.assert_not_called()

    @patch.dict(os.environ, {}, clear=True)
    @patch("src.puente.publish_report")
    def test_unconfigured_bridge_does_not_send(self, upload):
        self.assertFalse(publish_current(self.report))
        upload.assert_not_called()

    @patch.dict(os.environ, {"PUENTE_SITE_TOKEN": "mock"})
    @patch("src.puente.publish_report")
    def test_total_failure_does_not_replace_web(self, upload):
        for status in ("failed", "partial", "provider_denied", "not_yet_available"):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "previous web"):
                publish_current(dict(self.report, queries=[{"status": status}]))
        upload.assert_not_called()

    @patch.dict(os.environ, {"PUENTE_SITE_TOKEN": "mock"})
    @patch("src.puente.publish_report")
    @patch("src.report_delivery.send_email_html", side_effect=TimeoutError)
    def test_smtp_failure_does_not_undo_published_data(self, send, upload):
        self.assertTrue(publish_current(self.report))
        stage_email(self.private, self.today, "private body")
        with self.assertRaises(TimeoutError):
            deliver_current(self.report, self.private)
        upload.assert_called_once_with(self.report)
        send.assert_called_once_with(subject="Weekend Flight Report 2026-12-08", html_body="private body")

    @patch.dict(os.environ, {"PUENTE_SITE_TOKEN": "mock"})
    @patch("src.puente.publish_report", side_effect=TimeoutError)
    @patch("src.report_delivery.send_email_html")
    def test_bridge_failure_does_not_prevent_independent_email(self, send, upload):
        stage_email(self.private, self.today, "private body")
        with self.assertRaises(TimeoutError):
            publish_current(self.report)
        deliver_current(self.report, self.private)
        upload.assert_called_once()
        send.assert_called_once()

    @patch.dict(os.environ, {"PUENTE_SITE_TOKEN": "mock"})
    @patch("src.puente.publish_report")
    def test_empty_plan_valid(self, upload):
        self.assertTrue(publish_current(dict(self.report, pairs=[], queries=[])))
        upload.assert_called_once()


    @patch.dict(os.environ, {"PUENTE_SITE_TOKEN": "mock"})
    @patch("src.puente.publish_report")
    @patch("src.report_delivery.send_email_html")
    def test_incident_coverage_blocks_both_sinks(self, send, upload):
        stage_email(self.private, self.today, "private body")
        for pairs, complete, ok, filtered, failed in ((130, 0, 2, 2, 194), (123, 5, 15, 4, 167)):
            trips = [[f"out-{i}", f"in-{i}"] for i in range(pairs)]
            flights = [
                dict(outbound=out, inbound=inc, leg_type=leg, price=95)
                for out, inc in trips[:complete]
                for leg in ("outbound", "inbound")
            ]
            # One priced leg does not make a priced journey.
            out, inc = trips[-1]
            flights.append(dict(outbound=out, inbound=inc, leg_type="outbound", price=42))
            report = dict(self.report, pairs=trips, flights=flights,
                          queries=[{"status": s} for s in ["ok"] * ok + ["filtered_empty"] * filtered
                                   + ["failed"] * failed])
            for action in (lambda: publish_current(report), lambda: deliver_current(report, self.private)):
                with self.subTest(pairs=pairs), self.assertRaisesRegex(ValueError, rf"{complete}/{pairs}"):
                    action()
        upload.assert_not_called()
        send.assert_not_called()

    @patch.dict(os.environ, {"PUENTE_SITE_TOKEN": "mock"})
    @patch("src.puente.publish_report")
    def test_ordinary_partial_or_filtered_search_preserves_publication(self, upload):
        report = dict(self.report, queries=[{"status": s} for s in
                      ["filtered_empty", "ok", "failed", "failed"]])
        self.assertTrue(publish_current(report))
        upload.assert_called_once_with(report)

    def test_retried_run_after_web_failure_cannot_duplicate_successful_smtp(self):
        guard_path = Path(".github/scripts/kairos_daily_guard.py")
        spec = importlib.util.spec_from_file_location("delivery_guard", guard_path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        jobs = [{
            "name": "run-bot",
            "status": "completed",
            "conclusion": "failure",
            "steps": [
                {"name": "Publish current report to Puente", "conclusion": "failure"},
                {"name": "Run bot", "started_at": "2026-12-08T14:00:00Z", "conclusion": "success"},
            ],
        }]
        owns_current_attempt = [{"id": 7, "run_attempt": 2, "status": "in_progress"}]
        self.assertEqual(guard.inspect(owns_current_attempt, lambda *_: jobs, 7, 2, self.today), "skip")
        jobs[0]["steps"][-1]["conclusion"] = "failure"
        self.assertEqual(guard.inspect(owns_current_attempt, lambda *_: jobs, 7, 2, self.today), "retry")


if __name__ == "__main__":
    unittest.main()
