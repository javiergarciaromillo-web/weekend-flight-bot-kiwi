from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from src import store
from src.report import _horizon_radar
from src.scrapers import google_flights_ui as gf


RUN = date(2026, 12, 8)
OUT = date(2027, 2, 12)
INC = date(2027, 2, 15)
ROUTE = ("AMS", "BCN", OUT)
CARD = "6:30 PM\n-\n8:30 PM\nVueling\n2 hr\nAMS-BCN\nNonstop\n€29"
INCOMPLETE_CARD = "7:30 PM\n-\n9:30 PM\nKLM\n2 hr\nAMS-BCN\nNonstop"


class FakePage:
    def __init__(self, frames=(), status=200, redirect=None):
        self.frames = list(frames)
        self.status = status
        self.redirect = redirect
        self.mouse = mock.Mock()
        self.closed = False

    def goto(self, url, **kwargs):
        self.url = self.redirect or url
        return mock.Mock(status=self.status)

    def inner_text(self, selector):
        return self.frames.pop(0) if len(self.frames) > 1 else (self.frames[0] if self.frames else "")

    def wait_for_timeout(self, milliseconds):
        pass

    def title(self):
        return "Mock flights"

    def close(self):
        self.closed = True


class TestSearchEvidence(TestCase):
    def run_leg(self, page):
        evidence = {}
        with mock.patch.object(gf, "_save_debug"):
            return (gf._run_one_leg_search(page, *ROUTE, OUT, INC, coverage=evidence), evidence)

    def test_structured_one_way_url_has_expected_wire_fields(self):
        from urllib.parse import parse_qs, urlparse
        url = gf._build_google_flights_url("AMS", "BCN", "2027-01-15")
        query = parse_qs(urlparse(url).query)
        self.assertNotIn("q", query)
        self.assertEqual(query["curr"], ["EUR"])
        self.assertEqual(query["tfs"], [
            "CBwQAhoeEgoyMDI3LTAxLTE1agcIARIDQU1TcgcIARIDQkNOQAFIAXABggELCP___________wGYAQI"])
        for origin, destination in [("AMS", "BCN"), ("RTM", "BCN"),
                                    ("BCN", "AMS"), ("BCN", "RTM")]:
            token = parse_qs(urlparse(gf._build_google_flights_url(
                origin, destination, OUT.isoformat())).query)["tfs"][0]
            self.assertTrue(gf._structured_query_matches(token, origin, destination, OUT.isoformat()))
            self.assertFalse(gf._structured_query_matches(token, destination, origin, OUT.isoformat()))
            self.assertFalse(gf._structured_query_matches(token, origin, destination, INC.isoformat()))
        self.assertFalse(gf._structured_query_matches("not-valid!", "AMS", "BCN", OUT.isoformat()))

    def test_landing_page_is_failed_and_not_retried(self):
        body = "Find cheap flights to anywhere\nFind the cheapest days to fly"
        page = FakePage([body])
        with mock.patch.object(page, "title", return_value="Find Cheap Flights Worldwide & Book Your Ticket"):
            with self.assertRaises(gf.LegSearchError) as caught:
                self.run_leg(page)
        self.assertEqual((caught.exception.reason, caught.exception.retryable),
                         ("provider_search_landing_page", False))

    def test_transient_landing_page_does_not_prevent_valid_results(self):
        body = "Find cheap flights to anywhere\nFind the cheapest days to fly"
        page = FakePage([body, CARD])
        with mock.patch.object(page, "title", return_value="Find Cheap Flights Worldwide & Book Your Ticket"):
            rows, evidence = self.run_leg(page)
        self.assertEqual([row["price"] for row in rows], [29])
        self.assertFalse(evidence["provider_landing_page"])

    def test_waits_for_late_second_card(self):
        full = CARD + "\n" + INCOMPLETE_CARD + "\n€49"
        rows, evidence = self.run_leg(FakePage(["", CARD, full]))
        self.assertEqual([r["price"] for r in rows], [29, 49])
        self.assertEqual(evidence["card_count"], 2)

    def test_mixed_good_and_unreadable_card_is_partial(self):
        with self.assertRaises(gf.LegSearchError) as caught:
            self.run_leg(FakePage([CARD + "\n" + INCOMPLETE_CARD]))
        self.assertEqual((caught.exception.status, caught.exception.retryable), ("partial", True))

    def test_confirmed_empty_is_distinct_from_no_data(self):
        rows, evidence = self.run_leg(FakePage(["No flights found."]))
        self.assertEqual(rows, [])
        self.assertEqual(evidence["result_reason"], "provider_empty")
        with self.assertRaises(gf.LegSearchError) as caught:
            self.run_leg(FakePage(["Loading flights..."]))
        self.assertEqual((caught.exception.status, caught.exception.retryable), ("failed", True))

    def test_outside_sale_window_returns_terminal_distinct_state(self):
        with self.assertRaises(gf.LegSearchError) as caught:
            self.run_leg(FakePage(["This date is not available for booking yet"]))
        self.assertEqual((caught.exception.status, caught.exception.retryable), ("not_yet_available", False))

    def test_refused_or_wrong_date_is_not_retried(self):
        with self.assertRaises(gf.LegSearchError) as caught:
            self.run_leg(FakePage(status=403))
        self.assertEqual((caught.exception.status, caught.exception.retryable), ("provider_denied", False))
        wrong_date = gf._build_google_flights_url("AMS", "BCN", "2027-02-13")
        with self.assertRaises(gf.LegSearchError) as caught:
            self.run_leg(FakePage([CARD], redirect=wrong_date))
        self.assertEqual((caught.exception.reason, caught.exception.retryable), ("route_or_date_mismatch", False))

    def test_debug_io_failure_does_not_invalidate_quote(self):
        with mock.patch.object(gf, "_save_debug", side_effect=OSError("disk")):
            rows = gf._run_one_leg_search(FakePage([CARD]), *ROUTE, OUT, INC)
        self.assertEqual([r["price"] for r in rows], [29])

    @mock.patch("src.scrapers.google_flights_ui.GOOGLE_COLLECTION_PAUSED", False)
    def test_a_recoverable_query_uses_a_new_page_and_batch_stops_on_access_denial(self):
        pages, called = [], []
        context = mock.Mock()
        def new_page():
            page = FakePage()
            pages.append(page)
            return page
        context.new_page.side_effect = new_page
        playwright = mock.Mock()
        playwright.chromium.launch.return_value.new_context.return_value = context

        @contextmanager
        def fake_playwright():
            yield playwright

        def run(page, origin, destination, day, *_args, **kwargs):
            key = (origin, destination, day)
            called.append((page, key))
            if key == ROUTE and page is pages[0]:
                raise gf.LegSearchError("transient", retryable=True)
            if key == ROUTE:
                raise gf.LegSearchError("refused", "provider_denied")
            return []

        with TemporaryDirectory() as tmp, mock.patch.object(gf, "DEBUG_DIR", Path(tmp)), \
             mock.patch.object(gf, "sync_playwright", fake_playwright), \
             mock.patch.object(gf, "_run_one_leg_search", side_effect=run):
            diag, coverage = {}, {}
            self.assertEqual(gf.search_google_flights([(OUT, INC)], diagnostics=diag, coverage=coverage), [])
        self.assertEqual(len(pages), 2)
        self.assertEqual(called[-1], (pages[1], ROUTE))
        self.assertTrue(pages[1].closed)
        self.assertEqual(diag[ROUTE], "provider_denied")
        self.assertEqual(coverage[ROUTE]["attempts"], 2)

    @mock.patch("src.scrapers.google_flights_ui.GOOGLE_COLLECTION_PAUSED", False)
    def test_provider_denial_stops_unattempted_routes(self):
        context = mock.Mock()
        context.new_page.return_value = FakePage()
        playwright = mock.Mock()
        playwright.chromium.launch.return_value.new_context.return_value = context

        @contextmanager
        def fake_playwright():
            yield playwright

        with TemporaryDirectory() as tmp, mock.patch.object(gf, "DEBUG_DIR", Path(tmp)), \
             mock.patch.object(gf, "sync_playwright", fake_playwright), \
             mock.patch.object(gf, "_run_one_leg_search", side_effect=gf.LegSearchError("refused", "provider_denied")) as search:
            diag, coverage = {}, {}
            self.assertEqual(gf.search_google_flights([(OUT, INC)], diagnostics=diag, coverage=coverage), [])
        self.assertEqual(search.call_count, 1)
        self.assertEqual(set(diag.values()), {"provider_denied"})
        self.assertEqual(sorted(x["attempts"] for x in coverage.values()), [0, 0, 0, 1])


class TestStoredPriceCoverage(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.object(store, "DB_PATH", Path(tmp.name) / "test.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        store.init_db()

    def test_failed_and_partial_reruns_leave_previous_legs_but_not_a_fresh_signal(self):
        leg = dict(leg_date=OUT, leg_type="outbound", outbound=OUT, inbound=INC,
                   origin="AMS", destination="BCN", airline="Vueling", price=29,
                   source_url="https://example.invalid/flight")
        store.save_flight_observations(RUN, [leg], {ROUTE: "ok"})
        for status in ("failed", "partial", "provider_denied", "not_yet_available"):
            store.save_flight_observations(RUN, [dict(leg, price=19)], {ROUTE: status})
            with store.get_conn() as conn:
                self.assertEqual(conn.execute("SELECT price FROM flight_observations").fetchall(), [(29,)])
                self.assertEqual(conn.execute("SELECT status FROM query_observations").fetchall(), [(status,)])
            self.assertEqual(store.get_leg_learning_history(date(2027, 3, 1)), [])
        store.save_flight_observations(RUN, [], {ROUTE: "filtered_empty"})
        with store.get_conn() as conn:
            self.assertEqual(conn.execute("SELECT price FROM flight_observations").fetchall(), [])

    def test_latest_empty_and_last_verified_are_separate(self):
        store.save_weekend_snapshot(RUN, OUT, INC, 29, 49, 78, coverage_complete=True)
        store.save_weekend_snapshot(RUN, OUT, INC, 19, None, None, coverage_complete=False)
        sat = date(2027, 2, 13)
        radar = store.get_horizon_tracking([sat])[0]
        self.assertIsNone(radar["best_price"])
        self.assertEqual(radar["last_verified_price"], 78)
        self.assertEqual(radar["last_verified_status"], "not_current")
        self.assertIsNotNone(radar["last_verified_at"])
        self.assertIn("sin actualizar", _horizon_radar([radar]))
        store.save_weekend_snapshot(RUN, OUT, INC, 39, 59, 98, coverage_complete=True)
        radar = store.get_horizon_tracking([sat])[0]
        self.assertEqual(radar["best_price"], 98)
        self.assertNotIn("last_verified_price", radar)

    def test_incomplete_live_decision_does_not_overwrite_verified_same_day_history(self):
        diagnostics = {
            ("AMS", "BCN", OUT): "ok", ("RTM", "BCN", OUT): "filtered_empty",
            ("BCN", "AMS", INC): "ok", ("BCN", "RTM", INC): "filtered_empty",
        }
        rows = [
            dict(outbound=OUT, inbound=INC, leg_type="outbound", price=29),
            dict(outbound=OUT, inbound=INC, leg_type="inbound", price=49),
        ]
        self.assertTrue(store.trip_coverage_complete(OUT, INC, diagnostics))
        store.record_booking_decisions(RUN, rows, [(OUT, INC)], diagnostics)
        diagnostics[ROUTE] = "partial"
        self.assertFalse(store.trip_coverage_complete(OUT, INC, diagnostics))
        live = store.record_booking_decisions(RUN, rows[1:], [(OUT, INC)], diagnostics)
        with store.get_conn() as conn:
            self.assertEqual(conn.execute("SELECT price,coverage_complete FROM booking_decisions").fetchall(),
                             [(78, 1)])
        self.assertNotIn("comprar", str(live[(OUT, INC)]).casefold())

    def test_legacy_complete_observation_survives_first_failed_run_after_migration(self):
        with store.get_conn() as conn:
            conn.execute("INSERT INTO weekend_prices VALUES (?,?,?,?,?,?)",
                         (str(RUN), str(OUT), str(INC), 29, 49, 78))
            from src.decisions import FILTER_VERSION
            conn.execute("INSERT INTO booking_decisions VALUES (?,?,?,?,?,?,?,?)",
                         (str(RUN), FILTER_VERSION, str(OUT), str(INC), 78, 1, 0, "{}"))
        store.save_weekend_snapshot(RUN, OUT, INC, None, None, None, coverage_complete=False)
        radar = store.get_horizon_tracking([date(2027, 2, 13)])[0]
        self.assertIsNone(radar["best_price"])
        self.assertEqual(radar["last_verified_price"], 78)
        self.assertIsNone(radar["last_verified_at"])
