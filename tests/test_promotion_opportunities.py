import sqlite3
import unittest
from datetime import date, datetime, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from src.promotion_opportunities import evaluate, mark_published
from src.puente import build_bundle, pull

UTC = timezone.utc
OUT, BACK, SAT = '2027-02-18', '2027-02-21', '2027-02-20'
STATUS = {('AMS','BCN',OUT): 'filtered_empty', ('RTM','BCN',OUT): 'ok',
          ('BCN','AMS',BACK): 'ok', ('BCN','RTM',BACK): 'filtered_empty'}


def now(day='2026-12-08'):
    return datetime.fromisoformat(day + 'T12:00:00+00:00')


def booking(ts=now(), bookings=()):
    return dict(confirmed_bookings=list(bookings),
                confirmed_bookings_meta=dict(complete=True, generated_at=ts.isoformat(),
                                             coverage_from='2027-01-01', coverage_until='2027-06-30'))


def offer(ts=now(), price=80):
    def leg(a,b,day,name,nr):
        return dict(price=price-5, origin=a, destination=b, leg_date=day, airline=name,
                    outbound_departure='19:00', outbound_arrival='21:00',
                    all_in_quote=dict(currency='EUR', total=price, fare_id='economy-basic',
                                      included_extras='adult; personal item; fees included',
                                      observed_at=ts.isoformat(), flight_number=nr,
                                      url='https://www.transavia.com/booking'))
    return dict(outbound=OUT, inbound=BACK, weekend=SAT, fare=2*(price-5),
                tt={'requires_special_authorisation': False},
                legs={'outbound': [leg('RTM','BCN',OUT,'Transavia','HV123')],
                      'inbound': [leg('BCN','AMS',BACK,'KLM','KL456')]})


class OpportunityTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        for day in ('2026-12-01', '2026-12-02', '2026-12-03'):
            ts = now(day)
            self.assertEqual(self.run_offer(offer(ts, 100), ts=ts, feedback={}), ([], []))

    def run_offer(self, trip=None, ts=now(), statuses=STATUS, feedback=None, plan=None):
        return evaluate(self.db, [offer(ts) if trip is None else trip], statuses, ts.date(),
                        plan or {}, booking(ts) if feedback is None else feedback, now=ts)

    def test_unbooked_complete_exact_basket_and_repeat(self):
        visible, new = self.run_offer()
        self.assertEqual(visible, new)
        self.assertEqual(visible[0]['fare_eur'], 160)
        self.assertEqual(visible[0]['saving_eur'], 40)
        self.assertEqual(visible[0]['sample_days'], 3)
        self.assertEqual(self.run_offer()[1][0]['notification_id'], new[0]['notification_id'])
        mark_published(self.db, new)
        self.assertEqual(self.run_offer()[1], [])
        self.assertEqual(self.run_offer(offer(price=75))[1], [])
        self.assertEqual(self.run_offer(offer(price=60))[1][0]['fare_eur'], 120)

    def test_incomplete_coverage_even_with_full_quote_and_prior_samples(self):
        for bad in ('failed', 'partial', 'provider_denied', 'not_yet_available', None):
            self.assertEqual(self.run_offer(statuses={**STATUS, ('AMS','BCN',OUT):bad}), ([], []))

    def test_missing_stale_wrong_scope_booking_and_booked_or_conflicting_travel(self):
        bs = booking()
        booked = dict(weekend=SAT, outbound=OUT, status='confirmed')  # Partial blocks buy suggestions too.
        for snap in ({}, {'confirmed_bookings':[]}, booking(now('2026-12-02')), booking(bookings=[booked]),
                     {**bs,'confirmed_bookings_meta':{**bs['confirmed_bookings_meta'],'coverage_until':OUT}}):
            self.assertEqual(self.run_offer(feedback=snap), ([], []))
        self.assertEqual(self.run_offer(plan={'weekends':{SAT:'visiting_nl'}}), ([], []))
        trip = offer()
        trip['tt']['requires_special_authorisation'] = True
        self.assertEqual(self.run_offer(trip), ([], []))

    def test_bad_quote_cannot_notify(self):
        for bad in (None, {'total': 0}, {'currency':'USD'}, {'fare_id':'basic-not-comparable'},
                    {'included_extras':'checked baggage'}, {'url':'https://klm.com.invalid/x'},
                    {'observed_at':now('2026-12-02').isoformat()}, {'total': float('nan')}):
            trip = offer()
            row = trip['legs']['outbound'][0]
            if bad is None:
                row.pop('all_in_quote')
            else:
                row['all_in_quote'].update(bad)
            self.assertEqual(self.run_offer(trip), ([], []))

    def test_thresholds_are_both_required(self):
        self.assertEqual(self.run_offer(offer(price=89))[1], [])
        self.assertEqual(self.run_offer(offer(price=85))[1][0]['saving_eur'], 30)
        for day in ('2026-12-01', '2026-12-02', '2026-12-03'):
            ts = now(day)
            self.run_offer(offer(ts, 55), ts=ts, feedback={})
        self.assertEqual(self.run_offer(offer(price=46))[1], [])

    def test_no_previous_report_is_current_and_historical_snapshots_are_not_input(self):
        trip = offer(now('2026-12-07'))
        self.assertEqual(evaluate(self.db, [trip], STATUS, date(2026,12,7),
                                  {}, booking(), now=now()), ([], []))


class PromotionBridgeTests(unittest.TestCase):
    @patch.dict('os.environ', {'PUENTE_SITE_TOKEN':'test'})
    @patch('src.puente._request')
    def test_only_top_level_snapshot_may_attest_coverage(self, request):
        with TemporaryDirectory() as directory, patch('src.puente.FEEDBACK_PATH', Path(directory)/'private.json'):
            from src.puente import local_feedback
            request.return_value = {'feedback':booking()}
            pull()
            self.assertNotIn('confirmed_bookings_meta', local_feedback())
            request.return_value = {'feedback':{}, **booking()}
            pull()
            self.assertTrue(local_feedback()['confirmed_bookings_meta']['complete'])

    @patch('src.puente.local_feedback', return_value={})
    def test_report_has_no_campaign_derived_notification_and_keeps_payload_fields(self, feedback):
        with TemporaryDirectory() as directory:
            db = Path(directory)/'history.db'
            with sqlite3.connect(db) as con:
                con.execute('CREATE TABLE booking_decisions (run_date TEXT, outbound TEXT, inbound TEXT)')
            sample = offer()
            flights = [dict(row, outbound=OUT, inbound=BACK, leg_type=kind)
                       for kind, rows in sample['legs'].items() for row in rows]
            queries = [dict(origin=a,destination=b,date=d,status=s) for (a,b,d),s in STATUS.items()]
            bundle = build_bundle(dict(run_date='2026-11-27', pairs=[[OUT,BACK]], flights=flights,
                                       queries=queries, active_promotions=[]), db)
        self.assertEqual(bundle['meta']['active_promotions'], [])
        self.assertTrue(bundle['meta']['promotion_campaigns'])
        self.assertEqual(bundle['meta']['promotion_opportunities'], [])
        self.assertEqual(bundle['meta']['promotion_notifications'], [])
        self.assertFalse(bundle['trips'][0]['promotion']['drop'])
