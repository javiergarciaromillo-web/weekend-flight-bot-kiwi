"""Offline coverage regressions: no provider access, persistence or SMTP."""
from contextlib import contextmanager
from datetime import date
from unittest import TestCase, mock

from src.scrapers import google_flights_ui as gf


JUN_OUT, JUN_IN = date(2027, 6, 17), date(2027, 6, 21)
SEP_OUT, SEP_IN = date(2027, 9, 23), date(2027, 9, 26)
GOOGLE_ERROR = "Search results\nNo results returned.\nOops, something went wrong.\nReload"


def card(airline, dep, arr, stops, price, route="BCN-RTM"):
    return "\n".join((dep, "-", arr, airline, "2 hr 15 min", route, stops, price)) + "\n"


class Page:
    mouse = mock.Mock()

    def __init__(self, frames):
        self.frames = list(frames)

    def goto(self, url, **kwargs):
        self.url = url
        return mock.Mock(status=200)

    def inner_text(self, selector):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    def wait_for_timeout(self, ms):
        pass

    def title(self):
        return "Flight test fixture"


class CoverageClassificationTests(TestCase):
    def run_leg(self, text, *, route=("BCN", "RTM"), dates=(JUN_OUT, JUN_IN)):
        out, inc = dates
        coverage = {}
        frames = [text] if isinstance(text, str) else text
        with mock.patch.object(gf, "_save_debug"):
            flights = gf._run_one_leg_search(Page(frames), *route, out if route[1] == "BCN" else inc,
                                             out, inc, coverage=coverage)
        return flights, coverage

    def test_june_confirmed_connection_with_no_price_not_a_coverage_gap(self):
        late_afternoon = card("Transavia", "4:10 PM", "6:25 PM", "Nonstop", "€125")
        two_stops = card("Iberia, British Airways", "10:35 AM", "7:00 PM", "2 stops", "Price unavailable")
        flights, evidence = self.run_leg(late_afternoon + two_stops)
        self.assertEqual(flights, [])
        self.assertEqual(evidence["result_reason"], "no_compatible_flights")
        self.assertEqual(evidence["incomplete_cards"], 1)
        self.assertEqual(evidence["excluded_incomplete_cards"], 1)
        self.assertEqual(evidence["rejections"], {"schedule": 1})

    def test_only_confirmed_connections_can_establish_no_compatible_flights(self):
        two_stops = card("Iberia, British Airways", "10:35 AM", "7:00 PM", "2 stops", "Price unavailable")
        rows, evidence = self.run_leg(two_stops)
        self.assertEqual(rows, [])
        self.assertEqual(evidence["parsed_count"], 0)
        self.assertEqual(evidence["result_reason"], "no_compatible_flights")

    def test_excluded_card_does_not_hide_eligible_fare(self):
        nonstop = card("Transavia", "5:10 PM", "7:25 PM", "Nonstop", "€125")
        two_stops = card("Iberia, British Airways", "10:35 AM", "7:00 PM", "2 stops", "")
        rows, evidence = self.run_leg(nonstop + two_stops)
        self.assertEqual([r["price"] for r in rows], [125])
        self.assertEqual(evidence["excluded_incomplete_cards"], 1)

    def test_unknown_stops_or_nonstop_price_stay_partial(self):
        nonstop = card("Transavia", "5:10 PM", "7:25 PM", "Nonstop", "€125")
        for stops in ("Nonstop", "", "0 stops"):
            with self.subTest(stops=stops):
                missing = card("Transavia", "6:10 PM", "8:25 PM", stops, "Price unavailable")
                unrelated_price = "Travel the next day for €53"
                with self.assertRaises(gf.LegSearchError) as error:
                    self.run_leg(nonstop + missing + unrelated_price)
                self.assertEqual(error.exception.status, "partial")

    def test_http_200_provider_error_is_not_an_empty_search(self):
        for text in (GOOGLE_ERROR, GOOGLE_ERROR + "\nNo flights found."):
            with self.assertRaises(gf.LegSearchError) as error:
                self.run_leg(text, route=("RTM", "BCN"), dates=(SEP_OUT, SEP_IN))
            self.assertEqual((error.exception.status, error.exception.reason, error.exception.retryable),
                             ("failed", "provider_results_error", True))

    def test_transient_error_can_recover_during_poll(self):
        recovered = card("Transavia", "7:00 PM", "9:00 PM", "Nonstop", "€80", "RTM-BCN")
        flights, evidence = self.run_leg([GOOGLE_ERROR, recovered], route=("RTM", "BCN"),
                                         dates=(SEP_OUT, SEP_IN))
        self.assertEqual([r["price"] for r in flights], [80])
        self.assertFalse(evidence["provider_results_error"])

    @mock.patch("src.scrapers.google_flights_ui.GOOGLE_COLLECTION_PAUSED", False)
    def test_batch_does_not_retry_confirmed_exclusion(self):
        connection = card("Iberia, British Airways", "10:35 AM", "7:00 PM", "2 stops", "Price unavailable")
        calls = []

        class Fixtures(Page):
            def goto(self, url, **kwargs):
                response = super().goto(url, **kwargs)
                calls.append(url)
                expected = gf._build_google_flights_url("BCN", "RTM", JUN_IN.isoformat())
                self.frames = [connection if url == expected else "No flights found."]
                return response

        playwright = mock.Mock()
        playwright.chromium.launch.return_value.new_context.return_value.new_page.return_value = Fixtures([])

        @contextmanager
        def fake_playwright():
            yield playwright

        with mock.patch.object(gf, "sync_playwright", fake_playwright), \
             mock.patch.object(gf, "DEBUG_DIR", mock.Mock()), mock.patch.object(gf, "_save_debug"):
            diagnostics, coverage = {}, {}
            self.assertEqual(gf.search_google_flights([(JUN_OUT, JUN_IN)], diagnostics=diagnostics,
                                                     coverage=coverage), [])
        key = ("BCN", "RTM", JUN_IN)
        self.assertEqual(diagnostics[key], "filtered_empty")
        self.assertEqual(coverage[key]["result_reason"], "no_compatible_flights")
        self.assertEqual(coverage[key]["attempts"], 1)
        self.assertEqual(len(calls), 4)
