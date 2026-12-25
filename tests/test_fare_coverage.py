import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from src import main
from src.scrapers import google_flights_ui as scraper

THU = date(2026, 10, 22)
MON = date(2026, 10, 26)


def block(origin, destination, amount, *, dep="5:30 PM", airline="Vueling", stops="Nonstop"):
    return "\n".join((dep, "-", "7:35 PM", airline, "2 hr 5 min",
                      f"{origin}-{destination}", stops, amount))


class FareCoverageTests(unittest.TestCase):
    def test_parse_full_euro_tokens(self):
        for text, expected in {
            "€29": 29, "€9": 9, "€29,99": 29.99, "€29.99": 29.99,
            "€0": 0, "€-9": -9, "-€9": -9,
            "€2,500": 2500, "€2.500": 2500, "€2 500": 2500,
            "€20,000.50": 20000.50, "€20.000,50": 20000.50,
            "€20000": 20000, "€8,9,10": None,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(scraper._extract_price_from_line(text), expected)

    def test_price_bounds_and_existing_constraints_preserved(self):
        rows = [dict(airline="Vueling", departure_time="5:30 PM", arrival_time="7:35 PM",
                     stops="Nonstop", price=value)
                for value in (0, -1, 0.01, 9, 29, 30, 2000, 2000.01, float("nan"))]
        rows.extend([dict(rows[2], airline="Other"), dict(rows[2], stops="1 stop"),
                     dict(rows[2], departure_time="4:59 PM")])
        counts = scraper.Counter()
        results = scraper._filter_relevant_flights(rows, THU, "AMS", "BCN", rejections=counts)
        self.assertEqual([x["price"] for x in results], [0.01, 9, 29, 30, 2000])
        self.assertEqual(dict(counts), {"price_out_of_range": 4, "airline": 1,
                                       "stops": 1, "schedule": 1})

    def test_http_failure_classified_without_attempting_to_read_page(self):
        page = MagicMock()
        page.goto.return_value.status = 403
        with self.assertRaisesRegex(scraper.LegSearchError, "provider_http_denied") as captured:
            scraper._run_one_leg_search(page, "AMS", "BCN", THU, THU, MON)
        self.assertEqual(captured.exception.status, "provider_denied")
        self.assertFalse(captured.exception.retryable)
        page.wait_for_timeout.assert_not_called()

    @patch("src.main.GOOGLE_COLLECTION_PAUSED", False)
    @patch("src.scrapers.google_flights_ui.GOOGLE_COLLECTION_PAUSED", False)
    def test_main_exports_low_fare_filtered_and_failed_as_distinct(self):
        context = MagicMock()
        browser = context.__enter__.return_value.chromium.launch.return_value
        page = browser.new_context.return_value.new_page.return_value
        page.goto.return_value.status = 200
        page.url, page.title.return_value = "https://example.test/", "Synthetic fixture"

        def open_fixture(url, **kwargs):
            origin, destination = current[len(open_fixture.urls)]
            open_fixture.urls.append(url)
            if (origin, destination) == ("AMS", "BCN"):
                page.fixture = block(origin, destination, "€29")
            elif (origin, destination) == ("RTM", "BCN"):
                page.fixture = block(origin, destination, "€9", dep="4:59 PM")
            elif (origin, destination) == ("BCN", "RTM"):
                page.fixture = block(origin, destination, "€19")
            else:
                page.fixture = "No interpretable flight card"
            return page.goto.return_value

        current = [("AMS", "BCN"), ("BCN", "AMS"), ("RTM", "BCN"), ("BCN", "RTM"),
                   ("BCN", "AMS"), ("BCN", "AMS")]
        # URL is mocked: no network or live SMTP.
        open_fixture.urls = []
        page.goto.side_effect = open_fixture
        old_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as output:
            try:
                os.chdir(output)
                with patch.object(scraper, "sync_playwright", return_value=context), \
                     patch.object(scraper, "_maybe_handle_google_interstitials"), \
                     patch.object(scraper, "_collect_page_text", side_effect=lambda p: p.fixture), \
                     patch.object(scraper, "_save_debug"), \
                     patch.multiple(main, local_feedback=MagicMock(return_value={}),
                         load_plan=MagicMock(return_value={}), apply_feedback=MagicMock(return_value={}),
                         monitoring_plan=MagicMock(return_value=([(THU, MON)], [], [], [])),
                         joined_pairs=MagicMock(return_value=[]), save_weekend_snapshot=MagicMock(),
                         save_sampled_weekends=MagicMock(), save_flight_observations=MagicMock(),
                         record_booking_decisions=MagicMock(return_value={}),
                         get_horizon_tracking=MagicMock(return_value=[]),
                         get_market_learning_history=MagicMock(return_value=[]),
                         get_latest_learning_opportunities=MagicMock(return_value=[]),
                         get_leg_learning_history=MagicMock(return_value=[]),
                         feedback_html=MagicMock(return_value=""), send_email_html=MagicMock()) as _:
                    main.main()
                    main.send_email_html.assert_called_once()
                artifact = json.loads(Path("data/report/report.json").read_text())
                html = Path("data/report/report.html").read_text()
            finally:
                os.chdir(old_cwd)
        queries = {(q["origin"], q["destination"]): q for q in artifact["queries"]}
        self.assertEqual(queries["AMS", "BCN"]["matched_count"], 1)
        self.assertEqual(queries["RTM", "BCN"]["status"], "filtered_empty")
        self.assertEqual(queries["RTM", "BCN"]["rejections"], {"schedule": 1})
        self.assertEqual(queries["RTM", "BCN"]["attempts"], 1)
        self.assertEqual(queries["BCN", "AMS"]["status"], "failed")
        self.assertEqual(queries["BCN", "AMS"]["failure_reason"], "no_parsed_flights")
        self.assertEqual(queries["BCN", "AMS"]["attempts"], 3)
        self.assertIn(29, {item["price"] for item in artifact["flights"]})
        # Keep schedule-only exclusions in diagnostics, not the user-facing digest.
        self.assertNotIn("sin resultados compatibles", html)
        self.assertNotIn("horario: 1", html)
        self.assertIn("resultados interpretables", html)
