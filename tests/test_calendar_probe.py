from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from src.calendar_probe import probe, prices, compare, START
from src.quota import Batch


def response(path, **params):
    return dict(search_metadata=dict(status='Success'), search_parameters=params,
                prices=[dict(outbound_date=str(START), price=85),
                        dict(outbound_date=params['date_range_end'], price=91)])


class CalendarProbe(TestCase):
    def setUp(self):
        self.b = object.__new__(Batch)
        self.b.today = date(2026, 12, 22)
        self.b.replay = False
        self.b.version = 2
        self.b.q = dict(left=30, count=6, limit=7, audit=0)
        for key in ('src.quota.write', 'src.operations.write', 'src.quota.local_day'):
            p = patch(key, return_value=3 if key.endswith('write') else self.b.today)
            mock = p.start()
            self.addCleanup(p.stop)
            if key.endswith('local_day'):
                self.day = mock

    def test_limits(self):
        api = Mock()
        probe(self.b, 6, api)
        self.b.replay = True
        probe(self.b, 7, api)
        self.b.replay = False
        self.b.q['left'] = 15
        probe(self.b, 7, api)
        self.b.q['left'] = 20
        self.b.today = self.day.return_value = date(2027, 1, 6)
        probe(self.b, 7, api)
        api.assert_not_called()

    def test_four_debits_including_timeout(self):
        def api(path, **kw):
            self.assertEqual(self.b.q['count'], 7)
            if kw['date_range_end'] == str(START + timedelta(days=299)):
                raise RuntimeError('timeout')
            return response(path, **kw)
        spy = Mock(side_effect=api)
        for _ in range(6):
            self.b.q['count'] = 6
            probe(self.b, 7, spy)
            probe(self.b, 8, spy)
            self.b.today += timedelta(days=1)
            self.day.return_value = self.b.today
        self.assertEqual(spy.call_count, 4)
        self.assertEqual(self.b.q['left'], 26)
        self.assertIn('300d sin verificar', self.b.q['comparison'])
        self.assertIn('mínimos 2/2', self.b.q['comparison'])
        self.assertNotIn('AMS', self.b.q['calendar_trial'])

    def test_lost_lock(self):
        api = Mock()
        with patch('src.quota.write', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            probe(self.b, 7, api)
        api.assert_not_called()

    def test_controls(self):
        self.assertIn('mínimos 1/2, RTM más barato 0/1',
                      compare([60, 90, None], [80, 75, 55], [60, None, 55]))
        for bad in (dict(departure_id='AMS'), dict(stops=0), dict(currency='USD')):
            with self.assertRaises(ValueError):
                prices(lambda p, **kw: response(p, **{**kw, **bad}), 'AMS,RTM', 180)
        self.assertEqual(len(prices(response, 'AMS', 300)), 300)
