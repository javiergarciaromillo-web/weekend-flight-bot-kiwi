import unittest
from datetime import datetime
from unittest.mock import patch

from src import report_delivery


class ReportEmailWindowTest(unittest.TestCase):
    def test_local_boundaries_in_winter_and_summer(self):
        for day, opening, closing in (("2026-12-16", 12, 16), ("2027-07-16", 11, 15)):
            for hhmm, expected in ((f"{opening-1:02}:59:59", False),
                                   (f"{opening:02}:00:00", True),
                                   (f"{closing-1:02}:59:59", True),
                                   (f"{closing:02}:00:00", False)):
                with self.subTest(day=day, utc=hhmm):
                    at = datetime.fromisoformat(f"{day}T{hhmm}+00:00")
                    self.assertEqual(report_delivery.email_window_open(at), expected)

    def test_send_outside_window_cannot_touch_the_mailer(self):
        with patch("sys.argv", ["report_delivery", "send"]), \
             patch.object(report_delivery, "email_window_open", return_value=False), \
             patch.object(report_delivery, "deliver_current") as send:
            with self.assertRaisesRegex(SystemExit, "SMTP not attempted"):
                report_delivery.main()
            send.assert_not_called()

    def test_web_publication_does_not_depend_on_email_window(self):
        with patch("sys.argv", ["report_delivery", "publish"]), \
             patch.object(report_delivery, "load_current_report", return_value={}), \
             patch.object(report_delivery, "email_window_open", return_value=False), \
             patch.object(report_delivery, "publish_current", return_value=True) as publish:
            report_delivery.main()
            publish.assert_called_once_with({})
