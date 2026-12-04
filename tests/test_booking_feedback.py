import unittest
from datetime import date, timedelta
from unittest.mock import patch

from src.booking_feedback import (apply_confirmed_bookings, trip_active,
                                  partial_leg_options, review_purchases)
from src.puente import apply_feedback, feedback_html
from src.market_learning import booking_window_evidence, provisional_window_evidence
from src.decisions import FILTER_VERSION
from src import report


def booking(out='2027-02-05', back='2027-02-08', **extra):
    return dict(status='confirmed', weekend='2027-02-06',
                outbound=out, inbound=back, **extra)


class BookingFeedbackTests(unittest.TestCase):
    def test_explicit_purchase_and_joined_stay(self):
        plan = apply_confirmed_bookings({}, [booking(back='2027-02-15')])
        self.assertEqual(plan['weekends']['2027-02-06'], 'booked')
        self.assertEqual(plan['weekends']['2027-02-13'], 'covered')
        self.assertFalse(trip_active(plan, date(2027,2,12), date(2027,2,15)))
        self.assertTrue(trip_active(plan, date(2027,2,19), date(2027,2,22)))

    def test_partial_only_missing_leg_and_compatible_dates(self):
        plan = apply_feedback({}, {'confirmed_bookings':[booking(back=None)]})
        self.assertFalse(trip_active(plan, date(2027,2,5), date(2027,2,8)))
        good = dict(outbound=date(2027,2,5), inbound=date(2027,2,8),
                    out=[dict(price=20)], inc=[dict(price=60)])
        wrong = dict(good, outbound=date(2027,2,4), inc=[dict(price=1)])
        options = partial_leg_options(plan, [good, wrong])
        self.assertEqual(options[0][1], 'inbound')
        self.assertEqual(options[0][2][1]['price'], 60)
        full = apply_confirmed_bookings({}, [booking(back=None), booking(out=None)])
        self.assertEqual(full['weekends']['2027-02-06'], 'booked')

    def test_booked_week_excluded_from_all_long_range_alerts(self):
        sat, other = date(2027,4,10), date(2027,4,17)
        out, back = date(2027,4,9), date(2027,4,12)
        plan = {'weekends':{str(sat):'booked'}}
        learning = dict(run_date='2026-12-04',outbound=str(out),inbound=str(back),best_combo=12)
        radar = [dict(weekend=sat,best_price=12,checked_at='2026-12-04',outbound=out,inbound=back),
                 dict(weekend=other,best_price=100,checked_at='2026-12-04',outbound=None,inbound=None)]
        with patch.object(report,'get_weekend_history',return_value=[]), patch.object(
            report,'get_latest_learning_opportunities',return_value=[learning]):
            html = report.build_html_report(date(2026,12,4), [], pairs=[(out,back)],
                                           family_plan=plan, horizon_tracking=radar)
        self.assertNotIn('12 €', html)
        self.assertNotIn('Oportunidades observadas a largo plazo', html)
        self.assertIn('100 €',html)
        feedback = {'choices':{f'{out}|{back}':{'action':'Comprar ahora'}}}
        self.assertNotIn('Comprar ahora</b>',feedback_html(feedback,plan))

    def test_purchase_comparison_requires_comparable_basis(self):
        b=booking(purchased_on='2026-12-01',paid_fare_eur=150)
        quote=dict(outbound=b['outbound'],inbound=b['inbound'],run_date='2026-12-03',
                   price=120,coverage_complete=True,filter_version=FILTER_VERSION)
        self.assertEqual(review_purchases([b],[quote],date(2026,12,4)),[])
        b['fare_basis']='comparable_base_fare'
        result=review_purchases([b],[quote],date(2026,12,4))[0]
        self.assertEqual(result['possible_saving'],30)
        self.assertFalse(result['final'])


class TimingTests(unittest.TestCase):
    def test_alternatives_do_not_inflate_independent_weekends(self):
        quotes=[]
        for i in range(3):
            fri=date(2027,1,1)+timedelta(days=i*7)
            for out in (fri-timedelta(days=1),fri):
                for back in (fri+timedelta(days=2),fri+timedelta(days=3)):
                    for lead,price in ((90,100),(45,120),(7,150)):
                        quotes.append(dict(run_date=str(out-timedelta(days=lead)),outbound=str(out),
                                           inbound=str(back),price=price,holiday=False,
                                           coverage_complete=True,filter_version=FILTER_VERSION))
        result=booking_window_evidence(quotes,date(2027,4,1))
        self.assertEqual(result['status'],'insufficient')
        self.assertEqual(result['mature_trips'],3)

    def test_future_quotes_are_provisional_not_optimal(self):
        quotes=[]
        for i in range(8):
            out=date(2027,6,4)+timedelta(days=i*7)
            for lead,price in ((250,100),(180,120),(130,150)):
                quotes.append(dict(run_date=str(out-timedelta(days=lead)),outbound=str(out),
                                   inbound=str(out+timedelta(days=3)),price=price,holiday=False,
                                   coverage_complete=True,filter_version=FILTER_VERSION))
        as_of=date(2027,5,1)
        self.assertEqual(booking_window_evidence(quotes,as_of)['status'],'insufficient')
        self.assertEqual(provisional_window_evidence(quotes,as_of)['status'],'provisional')
