import json
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src import holidays
from src.coverage_followup import plan_independent_checks
from src.decisions import FILTER_VERSION
from src.market_learning import comparable_price


class AnnualCalendarTests(unittest.TestCase):
    def test_calendar_validates_year_and_requires_source(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'calendar.json'
            path.write_text(json.dumps({'years': {'2028': {
                'source': 'Synthetic regression fixture',
                'dates': {'2028-04-14': 'easter'},
            }}}))
            events, years = holidays.load_calendar(path)
            self.assertEqual(years, {2028})
            self.assertEqual(events[date(2028, 4, 14)], 'easter')
            path.write_text('{"years":{"2028":{"source":"","dates":{"2027-04-14":"easter"}}}}')
            with self.assertRaises(ValueError):
                holidays.load_calendar(path)

    def test_easter_matches_across_years_and_excludes_other_holidays_and_versions(self):
        target = date(2035, 3, 30)  # Friday; inputs are synthetic office calendars.
        as_of = target - timedelta(days=66)
        peers = [target - timedelta(weeks=52*n) for n in range(1, 9)]
        events = {target: 'easter', **{d: 'easter' for d in peers[:7]}, peers[7]: 'kings_day'}
        years = {d.year for d in events}
        with patch.object(holidays, 'HOLIDAY_EVENTS', events), patch.object(
            holidays, 'CONFIRMED_HOLIDAY_YEARS', years
        ):
            rows = [
                dict(run_date=d-timedelta(days=65), outbound=d, inbound=d+timedelta(days=3),
                     price=1 if i == 7 else 200, coverage_complete=True, holiday=True,
                     filter_version='old' if i == 6 else FILTER_VERSION)
                for i, d in enumerate(peers)
            ]
            found = comparable_price(target, target+timedelta(days=3), 150, True, rows, as_of)
            self.assertEqual(found['independent_weekends'], 6)
            self.assertEqual(found['reference'], 200)
            self.assertEqual(found['context'], 'mismo festivo NCIA')
            unknown = target.replace(year=2036)
            self.assertIsNone(comparable_price(unknown, unknown+timedelta(days=3),
                                               150, False, rows, unknown-timedelta(days=66)))

    def test_unknown_year_not_silently_normal(self):
        self.assertIsNone(holidays.holiday_signature(date(2028, 3, 24), date(2028, 3, 27)))


class CoverageQueueTests(unittest.TestCase):
    def test_priority_queue_uses_only_unverified_urgent_open_unique_legs(self):
        o, i = date(2027, 2, 4), date(2027, 2, 7)
        other = date(2027, 7, 2)
        today = date(2027, 1, 15)
        diag = {('AMS', 'BCN', o): 'ok', ('RTM', 'BCN', o): 'failed',
                ('BCN', 'AMS', i): 'filtered_empty', ('BCN', 'RTM', i): 'partial',
                ('BCN', 'RTM', i+timedelta(days=1)): 'not_yet_available',
                ('RTM', 'BCN', other): 'failed'}
        pairs = [(o, i), (o, i+timedelta(days=1)), (other, other+timedelta(days=2))]
        result = plan_independent_checks(today, pairs, diag, {})
        self.assertEqual([(r['origin'], r['destination']) for r in result],
                         [('RTM', 'BCN'), ('BCN', 'RTM')])
        self.assertTrue(all(r['status']=='pending_independent_check' for r in result))
        self.assertEqual(len(plan_independent_checks(today, pairs, diag, {}, limit=1)), 1)
        self.assertEqual(plan_independent_checks(today, pairs, diag,
                         {'weekends': {'2027-02-06': 'covered'}}), [])
