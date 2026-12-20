import unittest
from datetime import date
from src.serp_provider import budget, choose, decode

class TestProvider(unittest.TestCase):
    def test_limit(self):
        a = dict(plan_monthly_price=0, searches_per_month=250,
                 plan_searches_left=250, plan_renewal_date='2030-02-01')
        today = date(2030,1,1)
        self.assertEqual(budget(a,today),8)
        for option in [dict(plan_monthly_price=1),dict(plan_searches_left=11)]:
            with self.assertRaises(RuntimeError):
                budget(dict(a,**option),today)

    def test_skip_and_rank(self):
        days = [date(2030,1,i) for i in range(1,31)]
        a,b,c = (days[3],days[6]),(days[9],days[12]),(days[10],days[13])
        history = [dict(coverage_complete=True,run_date='2029-12-01',
                        outbound=b[0],inbound=b[1],price=80)]
        self.assertEqual(choose(days[0],[a,b,c],{'weekends':{'2030-01-05':'covered'}},
                                history,2),[b])

    def test_not_listed(self):
        d = date(2030,1,4)
        diag = {}
        f = dict(departure_airport=dict(id='AMS',time='2030-01-04 15:30'),
                 arrival_airport=dict(id='BCN',time='2030-01-04 17:45'),flight_number='VY 1')
        p = dict(search_metadata=dict(status='Success'),best_flights=[dict(flights=[f],price=80)])
        self.assertEqual(len(decode(p,d,True,diag,{})),1)
        self.assertEqual(diag['RTM','BCN',d],'partial')
        f['departure_airport']['time']='2030-01-04 15:29'
        self.assertFalse(decode(p,d,True,diag,{}))
