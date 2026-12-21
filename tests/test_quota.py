import os
import unittest
from datetime import date
from unittest.mock import patch
from src.quota import Batch,reconcile
from src.serp_provider import collect

D=date(2030,1,1)
ACCOUNT=dict(plan_monthly_price=0,searches_per_month=250,
             plan_searches_left=250,plan_renewal_date='2030-02-01')


class TestLimits(unittest.TestCase):
    def test_balance(self):
        q=reconcile(None,ACCOUNT,D)
        q.update(left=180,count=1)
        with self.assertRaises(RuntimeError):
            reconcile(q,ACCOUNT,D)
        self.assertEqual(reconcile(q,ACCOUNT,date(2030,1,2))['left'],180)
        for left in (0,15,16):
            with self.assertRaises(RuntimeError):
                reconcile(None,dict(ACCOUNT,plan_searches_left=left),D)
        self.assertEqual(reconcile(None,dict(ACCOUNT,plan_searches_left=17),D)['limit'],2)
        self.assertEqual(reconcile(q,dict(ACCOUNT,plan_renewal_date='2030-03-01'),date(2030,2,1))['left'],250)

    def test_disabled_development(self):
        from pathlib import Path
        self.assertNotIn('SERPAPI_KEY',Path('.github/workflows/validate-free.yml').read_text())
        self.assertNotIn('  push:',Path('.github/workflows/daily_report.yml').read_text())

    def test_replay_never_spends(self):
        with patch.dict(os.environ,{'KAIROS_REPLAY':'1'}), patch('src.quota.read',return_value=(None,0)), patch('src.serp_provider.request') as api:
            with self.assertRaises(Exception):
                collect(D,[],{},[],{},{})
            api.assert_not_called()

    def test_limit_enforced_before_request(self):
        with patch('src.quota.read',return_value=(None,0)),patch('src.quota.write',return_value=1) as write,patch('src.quota.local_day',return_value=D):
            batch=Batch(D,False)
            batch.q=reconcile(None,ACCOUNT,D)
            for _ in range(8):
                batch.debit('normal')
            with self.assertRaises(RuntimeError):
                batch.debit('normal')
            self.assertEqual(write.call_count,8)

    def test_whole_cycle(self):
        from datetime import timedelta
        for n in (28,29,30,31):
            q=None
            for i in range(n):
                today=D+timedelta(days=i)
                q=reconcile(q,dict(ACCOUNT,plan_renewal_date=str(D+timedelta(days=n))),today)
                self.assertLessEqual(q['limit'],8)
                q.update(left=q['left']-q['limit'], count=q['limit'])
            self.assertGreaterEqual(q['left'],15)

    def test_interruption_recovery(self):
        from copy import deepcopy
        from src import quota
        from src import serp_provider
        state={}
        def read(k):
            return deepcopy(state.get(k,(None,0)))
        def write(k,v,version):
            self.assertEqual(read(k)[1],version)
            state[k]=(deepcopy(v),version+1)
            return version+1
        def provider(path,**args):
            if path=='/account.json':
                return ACCOUNT
            if read('ledger')[0]['count']>2:
                raise RuntimeError('timeout')
            d=args['outbound_date']
            x,y,t,u=('AMS','BCN','18:00','20:00') if d=='2030-01-04' else ('BCN','AMS','17:00','19:00')
            leg=dict(departure_airport=dict(id=x,time=d+' '+t),
                     arrival_airport=dict(id=y,time=d+' '+u),flight_number='VY 22')
            return dict(search_metadata=dict(status='Success'),
                        best_flights=[dict(price=75,flights=[leg])])
        pairs=[(date(2030,1,4),date(2030,1,7)),(date(2030,1,11),date(2030,1,14))]
        with patch.dict(os.environ,{'PUENTE_SITE_TOKEN':'fixture','KAIROS_REPLAY':''}), patch.object(quota,'read',read), patch.object(quota,'write',write), patch.object(quota,'local_day',return_value=D), patch.object(serp_provider,'request',side_effect=provider) as api:
            _,rows=collect(D,pairs,{},[],{},{})
            self.assertEqual({r['leg_date'] for r in rows},set(pairs[0]))
            self.assertEqual(len([r for r in rows if (r['outbound'],r['inbound'])==pairs[0]]),2)
            self.assertEqual(read('ledger')[0]['count'],3)
            self.assertEqual(api.call_count,4)
            api.reset_mock()
            _,again=collect(D,pairs,{},[],{},{})
            self.assertEqual(rows,again)
            api.assert_not_called()
