import unittest
from datetime import date
import runpy

inspect = runpy.run_path('.github/scripts/kairos_daily_guard.py')['inspect']


class DailyReuse(unittest.TestCase):
    def check_attempt(self, conclusion, same_run=False):
        runs = [dict(id=1,run_attempt=1,status='completed'),
                dict(id=2,run_attempt=1,status='in_progress')]
        if same_run:
            runs = [dict(id=2,run_attempt=2,status='in_progress')]
        def jobs(rid, attempt):
            return [dict(name='run-bot',status='completed',steps=[
                dict(name='Collect fares and prepare report',conclusion=conclusion,
                     started_at='2026-12-20T23:05:00Z')])]
        return inspect(runs,jobs,2,2 if same_run else 1,date(2026,12,21),'collect')

    def test_collection_is_at_most_once(self):
        for result in ('success','failure','cancelled'):
            for retry in (True,False):
                self.assertEqual(self.check_attempt(result,retry),'skip')

    def test_never_started(self):
        self.assertEqual(self.check_attempt('skipped'),'run')
