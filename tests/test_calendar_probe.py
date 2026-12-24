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
            if kw['date_range_end'] == str(self.b.today + timedelta(days=320)):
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
        self.assertIn('280d sin verificar', self.b.q['comparison'])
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

    def test_existing_trial_no_retry_and_no_provider_text(self):
        q = self.b.q
        q['calendar_trial'] = dict(last='2026-12-21', results=['AMS 300d sin verificar'])
        api = Mock(side_effect=RuntimeError('sensitive raw data'))
        probe(self.b, 7, api)
        self.assertEqual(api.call_args.kwargs['date_range_end'], str(START + timedelta(days=179)))
        self.assertNotIn('sensitive', str(q))
        self.assertIn('error interno', q['comparison'])
        self.assertEqual(q['count'], 7)

    def test_diagnostic_labels(self):
        from src.calendar_probe import reason
        self.assertEqual(reason(RuntimeError('SerpApi HTTP 400')), 'SerpApi HTTP 400')
        self.assertNotIn('secret', reason(RuntimeError('SerpApi HTTP 400 secret')))
        for changes, expected in [({'prices': []}, 'vacía'), ({'prices': None}, 'ausente'),
                                  ({'prices': [{}]}, 'fecha inválida'),
                                  ({'prices': [{'outbound_date':'2031-02-01'}]}, 'fuera de rango')]:
            with self.assertRaisesRegex(ValueError, expected):
                prices(lambda p, **kw: {**response(p, **kw), **changes}, 'AMS', 180)

    def test_archive_and_mismatch(self):
        def api(path, **kw):
            data = response(path, **kw)
            data['search_metadata']['id'] = 'a' * 24
            data['search_parameters']['outbound_times'] = 'private value'
            return data
        probe(self.b, 7, api)
        q = self.b.q
        self.assertIn('discrepancia en outbound_times', q['comparison'])
        self.assertNotIn('private value', str(q))
        self.assertEqual(q['calendar_trial']['diagnostics'][0]['archive_id'], 'a' * 24)

    def test_calendar_empty_error_is_not_no_flights(self):
        import json
        from io import BytesIO
        from src.serp_provider import request
        payload = dict(search_metadata=dict(status='Success', id='b' * 24),
                       search_information=dict(flights_results_state='Fully empty'),
                       error='private provider message')
        def reply():
            response = BytesIO(json.dumps(payload).encode())
            response.status = 200
            return response
        with patch.dict('os.environ', SERPAPI_KEY='offline'), patch('http.client.HTTPSConnection') as conn:
            conn.return_value.getresponse.side_effect = reply
            probe(self.b, 7, request)
            q = self.b.q
            self.assertIn('sin verificar (Calendar devolvió Fully empty)', q['comparison'])
            self.assertEqual(q['calendar_trial']['diagnostics'][0]['archive_id'], 'b' * 24)
            self.assertNotIn('private provider message', str(q))
            self.assertEqual(conn.return_value.request.call_count, 1)
            with self.assertRaises(RuntimeError):
                request('/search.json', engine='google_flights')
            del payload['search_information']
            with self.assertRaisesRegex(ValueError, 'error del proveedor'):
                prices(request, 'AMS', 180)
