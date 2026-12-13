import importlib.util
import unittest
from pathlib import Path
from datetime import datetime, timezone

spec = importlib.util.spec_from_file_location('kairos_daily_guard',
    Path(__file__).resolve().parents[1] / '.github/scripts/kairos_daily_guard.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
AMS = guard.AMS

def run(rid=1, attempt=1, status='completed'):
    return dict(id=rid, run_attempt=attempt, status=status)
def job(conclusion=None, start='2026-12-05T14:00:00Z', state='in_progress'):
    return [dict(name='run-bot', status=state, steps=[dict(name='Run bot', started_at=start, conclusion=conclusion)])]
def skipjob():
    return [dict(name='run-bot', status='completed', conclusion='skipped')]
today = datetime(2026,12,5,tzinfo=AMS).date()
own = run(2, status='in_progress')
def verdict(rows, data, attempt=1):
    return guard.inspect(rows, lambda i,a: data[(i,a)], 2, attempt, today)
import io
from unittest.mock import patch, mock_open
base_env = dict(FORCE_REPORT='false', REPO='a/b', BRANCH='main', GITHUB_RUN_ID='2',
                GITHUB_RUN_ATTEMPT='1', GITHUB_OUTPUT='/unopened')
def invoke(sources, *, force=False, prior='success', fail=False):
    env = {**base_env, 'FORCE_REPORT': str(force).lower()}
    op = mock_open()
    with patch.dict(guard.os.environ,env,clear=True), patch.object(guard, 'pages',side_effect=sources) as pg, \
         patch.object(guard.time,'sleep'), patch('builtins.open',op), patch('sys.stderr',io.StringIO()):
        if fail:
            try: guard.main()
            except SystemExit as exc: assert 'indeterminate' in str(exc)
            else: raise AssertionError('Expected fail closed')
            op.assert_not_called()
        else:
            guard.main()
            value = ''.join(str(c.args[0]) for c in op().write.call_args_list)
            assert value == ('run=false\n' if prior == 'success' and not force else 'run=true\n')
    return pg.call_count
live_start = datetime.now(timezone.utc).isoformat()

class DailyGuardTest(unittest.TestCase):
    def test_scenario_01(self):
        assert verdict([run(status='in_progress'),own], {(1,1):job('success')})=='skip'

    def test_scenario_02(self):
        assert verdict([run(status='in_progress'),own], {(1,1):job(None)})=='retry'

    def test_scenario_03(self):
        assert verdict([run(status='in_progress'),own], {(1,1):[]})=='retry'

    def test_scenario_04(self):
        assert verdict([run(status='pending'),own], {})=='run'

    def test_scenario_05(self):
        assert verdict([run(attempt=2,status='queued'),own], {(1,1):job('success')})=='skip'

    def test_scenario_06(self):
        assert verdict([run(2,2,'in_progress')], {(2,1):job('success')},2)=='skip'

    def test_scenario_07(self):
        assert verdict([own], {},2)=='retry'

    def test_scenario_08(self):
        assert verdict([], {})=='retry'

    def test_scenario_09(self):
        assert verdict([own, run()],{(1,1):job('failure',state='completed')})=='retry'

    def test_scenario_10(self):
        assert verdict([own, run()],{(1,1):job('success', '2026-12-04T22:58:59Z')})=='run'

    def test_scenario_11(self):
        assert verdict([own, run()],{(1,1):job('success', '2026-12-04T23:00:00Z')})=='skip'

    def test_scenario_12(self):
        assert verdict([own, run()],{(1,1):skipjob()})=='run'

    def test_scenario_13(self):
        assert verdict([own, run()],{(1,1):[dict(name='daily-guard', conclusion='failure')]})=='run'

    def test_scenario_14(self):
        assert verdict([own, run()],{(1,1):[dict(name='daily-guard', conclusion='success')]})=='retry'

    def test_scenario_15(self):
        assert invoke([[own,run(status='in_progress')],job('success', live_start)])==2

    def test_scenario_16(self):
        assert invoke([[own],[own]],prior='none')==2

    def test_scenario_17(self):
        assert invoke([ValueError('bad API')]*5,fail=True)==5

    def test_scenario_18(self):
        assert invoke([[own,run(status='in_progress')],job(None, live_start)]*5,fail=True)==10

    def test_scenario_19(self):
        assert invoke([],force=True)==0
    def test_yesterday_cancelled_empty_not_retried(self):
        old = {**run(), 'conclusion': 'cancelled', 'updated_at': '2026-12-04T22:50:00Z'}
        self.assertEqual(verdict([old, own], {}), 'run')

    def test_today_cancelled_empty_indeterminate(self):
        unknown = {**run(), 'conclusion': 'cancelled', 'updated_at': '2026-12-05T14:40:00Z'}
        self.assertEqual(verdict([unknown, own], {(1,1): []}), 'retry')

    def test_today_cancelled_empty_cannot_obscure_positive_delivery(self):
        unknown = {**run(), 'conclusion': 'cancelled', 'updated_at': '2026-12-05T14:40:00Z'}
        self.assertEqual(verdict([unknown, run(3,status='in_progress'), own],
            {(1,1): [], (3,1): job('success')}), 'skip')

    def test_midnight_approximation_fails_closed(self):
        self.assertEqual(verdict([own, run()], {(1,1):job('success', '2026-12-04T22:59:59Z')}), 'retry')


class IndependentDeliveryGuards(unittest.TestCase):
    def assert_phases(self, web, smtp, expected, *, active=False, attempt=1):
        previous = run(2 if attempt == 2 else 1, status='in_progress' if active else 'completed')
        current = run(2, attempt, 'in_progress')
        rows = [current] if attempt == 2 else [previous, current]
        steps = [
            dict(name=label, conclusion=result,
                 started_at='2026-12-05T14:00:00Z' if result != 'skipped' else None)
            for label, result in [('Publish current report to Puente', web), ('Run bot', smtp)]
            if result != 'missing'
        ]
        jobs = [dict(name='run-bot', status=previous['status'],
                     completed_at=None if active else '2026-12-05T14:08:00Z', steps=steps)]
        observed = tuple(guard.inspect(rows, lambda *_: jobs, 2, attempt, today, phase)
                         for phase in ('web', 'smtp'))
        self.assertEqual(observed, expected)

    def test_sent_mail_does_not_prevent_publication(self):
        self.assert_phases('failure', 'success', ('run', 'skip'))
        self.assert_phases('skipped', 'success', ('run', 'skip'))

    def test_already_published_does_not_prevent_first_email(self):
        self.assert_phases('success', 'skipped', ('skip', 'run'))

    def test_ambiguous_smtp_does_not_prevent_web_recovery(self):
        self.assert_phases('failure', 'failure', ('run', 'retry'))

    def test_ambiguous_web_does_not_replace_a_published_snapshot(self):
        self.assert_phases(None, 'skipped', ('retry', 'run'), active=True)

    def test_successful_phases_stay_skipped_on_workflow_retry(self):
        self.assert_phases('success', 'success', ('skip', 'skip'), attempt=2)

    def test_retried_web_only_does_not_send_duplicate_mail(self):
        self.assert_phases('failure', 'success', ('run', 'skip'), attempt=2)

    def test_terminal_failure_does_not_claim_publication(self):
        self.assert_phases('failure', 'skipped', ('run', 'run'))
