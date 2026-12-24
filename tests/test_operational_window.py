from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import patch

from src import pi_feed, pi_plan, serp_provider
from src.horizon import monitoring_plan, horizon_counts, operational


class OperationalWindow(TestCase):
    today = date(2030, 1, 1)

    def test_inclusive_boundary(self):
        for lead, expected in [(-1, False), (0, True), (320, True), (321, False)]:
            self.assertEqual(operational(self.today, self.today + timedelta(days=lead)), expected)

    def test_no_debit_even_during_emergency(self):
        far = self.today + timedelta(days=321)
        pair = (far - timedelta(days=4), far)
        with patch.object(serp_provider, 'request') as api, patch('src.quota.Batch') as batch:
            for emergency in (False, True):
                with self.assertRaises(RuntimeError):
                    serp_provider.collect(self.today, [pair], {}, [], {}, {}, emergency=emergency)
            self.assertFalse(serp_provider.choose(self.today, [pair], {}, [], 7))
            api.assert_not_called()
            batch.assert_not_called()

    def test_distant_gap_does_not_open_account_or_batch(self):
        key = ('BCN', 'AMS', self.today + timedelta(days=321))
        with patch.dict('os.environ', {'SERPAPI_KEY':'fixture','KAIROS_REPLAY':'0'}), \
             patch.object(pi_feed, 'Batch') as batch, patch.object(serp_provider, 'request') as api:
            pi_feed.fill(self.today, [], {key: []}, {key:'failed'}, {}, [], {})
            api.assert_not_called()
            batch.assert_not_called()

    def test_counts_are_disjoint_and_partial_is_pending(self):
        obs = {('AMS','BCN', self.today + timedelta(days=n)): status
               for n, status in [(320,'ok'), (321,'partial'), (365,'filtered_empty')]}
        bands = horizon_counts(self.today, obs)
        self.assertEqual(bands['operational']['priced'], 1)
        self.assertEqual(bands['exploration'], dict(legs=2, priced=0, filtered=1, pending=1))

    def test_rotation_and_capacity(self):
        count = 0
        for n in range(14):
            day = self.today + timedelta(days=n)
            start = day + timedelta(days=65)
            plan = {'required_from':str(start)}
            base, visible, _, _ = monitoring_plan(day, start, plan)
            late = [(a,b) for a,b in base if not operational(day,b)]
            selected = pi_plan.select(day, base, plan, late)
            self.assertTrue(all(b <= day + timedelta(days=365) for a,b in selected))
            self.assertLessEqual(len({k for p in selected for k in enumerate(p)}),74)
            extra = [p for p in selected if not operational(day,p[1])]
            self.assertLessEqual(len(extra),1)
            count += len(extra)
            self.assertIn(base[0],selected)
            self.assertGreater((visible[-1]-day).days,320)
        self.assertGreater(count,0)

    def test_email_distinguishes_exploration(self):
        from src.report import build_html_report
        obs = {('AMS','BCN',self.today): 'ok',
               ('BCN','RTM',self.today + timedelta(days=321)): 'failed'}
        with patch('src.report.get_latest_learning_opportunities',return_value=[]):
            html = build_html_report(self.today, [], diagnostics=obs)
        self.assertIn('1/1 trayectos verificados', html)
        self.assertIn('0/1 trayectos verificados', html)
        self.assertIn('321–365 días', html)
