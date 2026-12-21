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
