import json
from pathlib import Path
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.research.intraday_rejection import CONFIG, execution, five_minutes, signal, simulate
from tests.test_intraday_target import session


class RejectionTests(unittest.TestCase):
    def setUp(self):
        self.day = '2024-11-04'
        self.bars = session(self.day)['bars']

    def test_stop_wins_when_target_also_touched(self):
        self.bars[30].update(open=100, high=100.2, low=99, close=100)
        d = execution(self.bars, 30, 100.1, 500000, CONFIG)
        self.assertEqual(d['exit_reason'], 'stop')
        self.assertLess(d['net_pnl'], 0)
        self.assertLess(d['entry_price'], 100)
        self.assertGreater(d['exit_price'], d['stop_price'])
        self.assertLessEqual(-d['net_pnl'], 500000*.0025)

    def test_target_costs_and_stop_gap(self):
        self.bars[31].update(low=99)
        d = execution(self.bars, 30, 100.1, 500000, CONFIG)
        self.assertEqual(d['exit_reason'], 'target')
        self.assertEqual(d['exit_time'], '09:46')
        self.assertGreater(d['exit_price'], d['target_price'])
        self.assertAlmostEqual(sum(d['fees'].values()), d['charges'])
        self.bars[31].update(open=101, high=101, low=99)
        d = execution(self.bars, 30, 100.1, 500000, CONFIG)
        self.assertEqual(d['exit_reason'], 'stop')
        self.assertAlmostEqual(d['exit_price'], 101*1.0002)

    def test_time_exit_and_oversized_stop(self):
        d = execution(self.bars, 30, 100.1, 500000, CONFIG)
        self.assertEqual(d['exit_reason'], 'time')
        self.assertEqual(d['exit_time'], '10:15')
        d = execution(self.bars, 350, 100.1, 500000, CONFIG)
        self.assertEqual(d['exit_time'], '15:15')
        self.assertIsNone(execution(self.bars, 30, 101, 500000, CONFIG))

    def test_complete_five_minute_bars_and_vwap(self):
        self.assertEqual(five_minutes(self.bars[:4]), [])
        candles = five_minutes(self.bars[:6])
        self.assertEqual(len(candles),1)
        self.assertEqual(candles[0]['end'],4)
        self.assertEqual(candles[0]['vwap'],100)

    def test_signals_only_use_history_through_signal(self):
        candles = [dict(open=100,high=100.2,low=99.7,close=100,vwap=100,end=i*5+4) for i in range(9)]
        candles[6].update(open=100.02,high=100.3,low=99.95,close=100)
        self.assertIsNotNone(signal(candles,6,'range'))
        self.assertEqual(signal(candles,6,'range'),signal(candles[:7],6,'range'))
        candles[3].update(high=100.3,low=99.7,vwap=100.15)
        candles[4].update(high=100.2,low=99.6)
        candles[5].update(open=99.9,close=100.05,vwap=100.05)
        candles[6].update(open=100.05,high=100.1,low=99.8,close=99.85,vwap=100)
        self.assertIsNotNone(signal(candles,6,'pullback'))
        self.assertEqual(signal(candles,6,'pullback'),signal(candles[:7],6,'pullback'))

    def test_no_signal_keeps_cash_and_incomplete_data_rejected(self):
        r = simulate({self.day:session(self.day)},[self.day],'range')
        self.assertEqual(r['days'],[])
        self.assertEqual(len(r['skipped']),1)
        self.assertEqual(r['final_capital'],500000)
        broken = session(self.day)
        broken['bars'].pop()
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            simulate({self.day:broken},[self.day],'range')

    def test_break_close_then_next_open_entry_compounds_and_invalidates(self):
        dates = [self.day,'2024-11-05']
        records = {day:session(day,{'09:50':[100,100,99.99,99.99],
                                   '09:51':[99.99,100,99.5,99.99]}) for day in dates}
        def controlled_signal(candles,i,setup):
            return dict(stop=100.1,support=99,reason='Test signal') if i==6 else None
        with patch('core.research.intraday_rejection.signal',side_effect=controlled_signal):
            r = simulate(records,dates,'range')
        self.assertEqual(len(r['days']),2)
        a,b = r['days']
        self.assertEqual(a['signal_time'],'09:49')
        self.assertEqual(a['entry_time'],'09:51')
        self.assertEqual(a['exit_reason'],'target')
        self.assertEqual(a['closing_capital'],b['opening_capital'])
        records[self.day] = session(self.day,{'09:50':[100,101,99.99,99.99]})
        with patch('core.research.intraday_rejection.signal',side_effect=controlled_signal):
            r = simulate(records,[self.day],'range')
        self.assertEqual(r['days'],[])

    def test_saved_reports_reconcile_and_both_apps_serve_them(self):
        from dashboard.api.intraday import router
        from dashboard.shared import create_app
        direct = FastAPI()
        direct.include_router(router)
        root = Path(__file__).resolve().parents[1]
        baseline = json.loads((root/'dashboard/reports/hdfcbank-short-target.json').read_text())
        for setup in ('pullback','range'):
            name = 'hdfcbank-short-'+setup
            r = json.loads((root/f'dashboard/reports/{name}.json').read_text())
            self.assertEqual(r['input_sha256'],baseline['input_sha256'])
            self.assertEqual(len(r['days'])+len(r['skipped']),r['expected_sessions'])
            self.assertEqual(r['success_days']+r['failure_days'],len(r['days']))
            self.assertAlmostEqual(sum(d['net_pnl'] for d in r['days']),r['final_pnl'])
            self.assertAlmostEqual(r['starting_capital']+r['final_pnl'],r['final_capital'])
            for d in r['days']:
                self.assertLess(d['signal_time'],d['entry_time'])
                self.assertTrue(any(a<=d['entry_time']<b for a,b in CONFIG['entry_windows']))
                self.assertAlmostEqual(d['opening_capital']+d['net_pnl'],d['closing_capital'])
            for app in (direct,create_app()):
                with TestClient(app) as client:
                    self.assertEqual(client.get('/api/intraday/backtests/'+name).json(),r)


if __name__=='__main__':
    unittest.main()
