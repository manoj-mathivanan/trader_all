from collections import deque
from copy import deepcopy
import unittest
from core.research.inside_bar_portfolio import Bars,prepare,simulate
from tests.test_intraday_target import session


class SerialPortfolioTests(unittest.TestCase):
    day='2024-11-04'

    def fixture(self,volume=2000):
        changes={'09:19':[100,100.1,99.9,100],
                 '09:20':[100.04,100.08,99.98,100.04],
                 '09:21':[100.04,100.15,100,100.12],
                 '09:22':[100.12,100.4,100.12,100.35],
                 '09:24':[100.2,100.3,100.1,100.2],
                 '09:25':[100.2,100.25,100.15,100.2],
                 '09:26':[100.2,100.4,100.2,100.35],
                 '09:27':[100.35,100.7,100.35,100.6]}
        bars=session(self.day,changes)['bars']
        for b in bars:b['volume']=volume
        return bars

    def prepared(self,bars):
        return prepare(self.day,bars,deque([[5000]*75 for _ in range(20)],maxlen=20))

    def test_serial_reentry_all_capital_and_no_overlap(self):
        data=self.prepared(self.fixture())
        r=simulate({self.day:{'A':data}},[self.day],['A'])
        self.assertGreaterEqual(len(r['trades']),2)
        a,b=r['trades'][:2]
        self.assertEqual(a['entry_time'],'09:22')
        self.assertAlmostEqual(a['entry_price'],100.12*1.0002)
        self.assertEqual(a['exit_time'],'09:22')
        self.assertGreater(b['entry_time'],a['exit_time'])
        self.assertEqual(b['opening_capital'],a['closing_capital'])
        self.assertEqual(a['quantity'],int(a['opening_capital']*5/a['entry_price']))
        self.assertEqual(r['traded_sessions'],1)

    def test_simultaneous_signal_uses_fixed_priority(self):
        a=self.prepared(self.fixture())
        r=simulate({self.day:{'A':a,'B':a}},[self.day],['B','A'])
        self.assertTrue(all(t['symbol']=='B' for t in r['trades']))
        self.assertGreater(r['counters']['simultaneous_candidate_minutes'],0)
        self.assertGreater(r['counters']['lower_priority_candidates_skipped'],0)

    def test_volume_filter_and_prior_session_denominator(self):
        low=self.prepared(self.fixture(volume=500))
        base=simulate({self.day:{'A':low}},[self.day],['A'])
        filtered=simulate({self.day:{'A':low}},[self.day],['A'],relative_volume_min=1.5)
        self.assertGreater(len(base['trades']),0)
        self.assertEqual(filtered['trades'],[])
        high=self.prepared(self.fixture(volume=2000))
        r=simulate({self.day:{'A':high}},[self.day],['A'],relative_volume_min=1.5)
        self.assertGreater(len(r['trades']),0)
        self.assertTrue(all(t['relative_volume']==2 for t in r['trades']))
        missing=prepare(self.day,self.fixture(),deque(maxlen=20))
        self.assertEqual(simulate({self.day:{'A':missing}},[self.day],['A'],relative_volume_min=1.5)['trades'],[])

    def test_busy_account_ignores_other_signals_and_resets_stale_setups(self):
        bars=self.fixture()
        for b in bars[7:]:b.update(open=100.12,high=100.15,low=100.1,close=100.12)
        a=self.prepared(bars)
        b=self.prepared(self.fixture())
        r=simulate({self.day:{'A':a,'B':b}},[self.day],['A','B'])
        self.assertEqual(len(r['trades']),1)
        self.assertEqual(r['trades'][0]['symbol'],'A')
        self.assertEqual(r['trades'][0]['holding_minutes'],180)

    def test_future_volume_does_not_change_earlier_signal(self):
        bars=self.fixture()
        changed=deepcopy(bars)
        changed[10]['volume']=1e12
        a=simulate({self.day:{'A':self.prepared(bars)}},[self.day],['A'],relative_volume_min=1.5)
        b=simulate({self.day:{'A':self.prepared(changed)}},[self.day],['A'],relative_volume_min=1.5)
        self.assertEqual(a['trades'][0],b['trades'][0])

    def test_missing_universe_session_not_silently_dropped(self):
        r=simulate({self.day:{'A':self.prepared(self.fixture())}},[self.day],['A','B'])
        self.assertEqual(r['trades'],[])
        self.assertIn('incomplete',r['skipped'][0]['reason'])
        self.assertEqual(r['final_capital'],500000)

    def test_boundary_sensitivity_uses_prior_indicators_and_original_level(self):
        bars=self.fixture()
        data=self.prepared(bars)
        original=simulate({self.day:{'A':data}},[self.day],['A'],entry_mode='boundary')
        self.assertEqual(original['trades'][0]['entry_time'],'09:21')
        self.assertAlmostEqual(original['trades'][0]['entry_price'],100.1*1.0002)
        self.assertIsNone(original['trades'][0]['confirmation_time'])
        changed=deepcopy(bars)
        changed[6].update(low=99.9,close=99.95)
        modified=simulate({self.day:{'A':self.prepared(changed)}},[self.day],['A'],entry_mode='boundary')
        self.assertEqual(original['trades'][0],modified['trades'][0])
        completed=simulate({self.day:{'A':self.prepared(changed)}},[self.day],['A'])
        self.assertNotEqual(completed['trades'][0]['entry_time'],'09:22')


if __name__=='__main__':
    unittest.main()
