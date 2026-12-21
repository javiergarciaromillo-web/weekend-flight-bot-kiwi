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

    def test_nearest_weekend_and_rotation(self):
        from datetime import timedelta
        from src.planner import generate_weekend_pairs
        start = date(2030, 1, 1)
        pairs = generate_weekend_pairs(start, 4)
        core = {(date(2030, 1, a), date(2030, 1, b))
                for a,b in [(3,6), (3,7), (4,7)]}
        for cap in range(9):
            chosen = choose(start, pairs, {}, [], cap)
            legs = {key for p in chosen for key in enumerate(p)}
            self.assertLessEqual(len(legs), cap)
            self.assertNotIn((date(2030,1,4),date(2030,1,6)), chosen)
            if cap >= 4:
                self.assertTrue(core.issubset(chosen))
            if cap >= 6:
                self.assertIn((date(2030,1,11), date(2030,1,14)), chosen)
            if cap == 7:
                self.assertEqual(len(legs), 6)
            if cap == 8:
                self.assertTrue(any(a.day >= 17 for a,b in chosen))
        for status in [{'weekends': {'2030-01-05':'covered'}},
                       {'partial_weekends': {'2030-01-05':{}}}]:
            chosen = choose(start, pairs, status, [], 6)
            self.assertTrue({(a+timedelta(days=7),b+timedelta(days=7))
                             for a,b in core}.issubset(chosen))
            self.assertFalse(any(a.day <= 5 for a,b in chosen))

    def test_rotate_weekend_not_just_flight_pair(self):
        from datetime import timedelta
        from src.planner import generate_weekend_pairs
        start = date(2030, 1, 1)
        options = generate_weekend_pairs(start, 4)
        history = [dict(coverage_complete=True, run_date=start-timedelta(days=1),
                        outbound=date(2030,1,18), inbound=date(2030,1,21), price=70)]
        chosen = choose(start, options, {}, history, 8)
        self.assertIn((date(2030,1,25), date(2030,1,28)), chosen)
        self.assertFalse(any(a.day in (17,18) for a,b in chosen))

    def test_no_synthetic_pair_or_duplicate_charge(self):
        from src.planner import generate_weekend_pairs
        today = date(2030, 1, 1)
        pairs = generate_weekend_pairs(today, 1)
        self.assertEqual(choose(today, [], {}, [], 8), [])
        self.assertEqual(choose(today, pairs * 2, {}, [], 4), sorted(pairs))
        subset = pairs[:1] + pairs[2:]
        self.assertEqual(choose(today, subset, {}, [], 4), sorted(subset))
