import json
from pathlib import Path
import unittest
from unittest.mock import patch

from core.research.intraday_indicators import (
    ISIN, exit_trade, fees_for, indicator_series, position_size, signal, simulate,
)
from tests.test_intraday_target import session


def record(day, changes=None):
    return {**session(day, changes), 'instrument': {'isin': ISIN}}


class IndicatorBacktestTests(unittest.TestCase):
    def test_indicators_wilder_seed_sma_and_prefix_causality(self):
        bars = [dict(open=100+i, high=102+i, low=99+i, close=101+i) for i in range(40)]
        values = indicator_series(bars)
        self.assertIsNone(values[13]['rsi'])
        self.assertEqual(values[14]['rsi'], 100)
        self.assertIsNone(values[18]['ma'])
        self.assertEqual(values[19]['ma'], 110.5)
        self.assertAlmostEqual(values[1]['sar'],99)
        self.assertAlmostEqual(values[2]['sar'],99)
        self.assertAlmostEqual(values[3]['sar'],99.2)
        for i in range(1,len(bars)):
            self.assertEqual(indicator_series(bars[:i]),values[:i])
        # After 14 unit gains, a unit loss is Wilder gain=13/14, loss=1/14.
        bars[15]['close'] = bars[14]['close']-1
        self.assertAlmostEqual(indicator_series(bars)[15]['rsi'],100*13/14)
        flat = [dict(open=100,high=100,low=100,close=100) for _ in range(20)]
        self.assertEqual(indicator_series(flat)[-1]['rsi'],50)

    def test_sar_reversal_and_acceleration(self):
        bars = [dict(open=100+i,high=102+i,low=99+i,close=101+i) for i in range(15)]
        bars.append(dict(open=115,high=116,low=90,close=91))
        v=indicator_series(bars)
        self.assertEqual(v[-1]['sar'],116)
        # Following a reversal the SAR remains beyond the previous two highs.
        bars.append(dict(open=91,high=92,low=89,close=90))
        self.assertEqual(indicator_series(bars)[-1]['sar'],116)

    def test_strict_all_ohlc_and_doji(self):
        b=dict(open=101,high=103,low=100.5,close=102)
        v=dict(rsi=51,ma=100,sar=99)
        self.assertEqual(signal(b,v),'long')
        self.assertIsNone(signal(b,{**v,'rsi':50}))
        self.assertIsNone(signal({**b,'low':100},v))
        self.assertIsNone(signal({**b,'open':102},v))
        red=dict(open=99,high=99.5,low=97,close=98)
        self.assertEqual(signal(red,dict(rsi=49,ma=100,sar=101)),'short')
        self.assertIsNone(signal(red,dict(rsi=49,ma=100,sar=None)))

    def test_skip_then_ambiguous_stop_and_adverse_gap_both_directions(self):
        for direction in ('long','short'):
            target,stop=(100.3,99.9) if direction=='long' else (99.7,100.1)
            bars=[dict(time='09:15',open=100,high=100,low=100),
                  dict(time='09:16',open=100,high=101,low=99),
                  dict(time='09:17',open=100,high=101,low=99)]
            price,j,reason,ambiguous=exit_trade(bars,0,target,stop,direction)
            self.assertEqual((price,j,reason,ambiguous),(stop,2,'Stop loss',True))
            bars[2]['open']=99 if direction=='long' else 101
            self.assertEqual(exit_trade(bars,0,target,stop,direction),
                             (bars[2]['open'],2,'Stop loss (gap)',False))

    def test_target_and_hard_cutoff_does_not_inspect_future_extremes(self):
        bars=[dict(time='15:13',open=100,high=100,low=100),
              dict(time='15:14',open=100,high=102,low=98),
              dict(time='15:15',open=100.1,high=110,low=90)]
        self.assertEqual(exit_trade(bars,0,100.3,99.9,'long'),(100.1,2,'Session exit',False))
        bars[2].update(time='15:00',open=100,high=100.4,low=100)
        self.assertEqual(exit_trade(bars,0,100.3,99.9,'long'),(100.3,2,'Target reached',False))
        bars[2].update(open=100.5,high=100.6,low=100.4)
        self.assertEqual(exit_trade(bars,0,100.3,99.9,'long'),(100.3,2,'Target reached',False))

    def test_sizing_reserves_both_legs_and_short_fee_sides(self):
        for direction in ('long','short'):
            q=position_size(500000,100,99.9,100.3,direction,'2026-11-04')
            reserve=sum(fees_for(100,100.3,q,direction,'2026-11-04').values())
            self.assertLessEqual(q*100/5+reserve,500000)
            next_reserve=sum(fees_for(100,100.3,q+1,direction,'2026-11-04').values())
            self.assertGreater((q+1)*100/5+next_reserve,500000)
        f=fees_for(100,99,100,'short','2026-11-04')
        self.assertAlmostEqual(f['stt'],100*100*.00025)
        self.assertAlmostEqual(f['stamp'],99*100*.00003)
        self.assertEqual(position_size(1,100,99,101,'long','2026-11-04'),0)

    def test_warmup_continuity_first_signal_one_per_day_compounding(self):
        warmup='2025-11-04'
        expected=['2025-11-06','2025-11-07']
        data={day:record(day,{'09:15':[100,100.1,99.9,100.1],
             '09:16':[100,102,98,100], '09:17':[100.1,100.5,100,100.4]}) for day in [warmup,*expected]}
        def controlled(b,v):
            return 'long' if b['time']=='09:15' else None
        with patch('core.research.intraday_indicators.signal',side_effect=controlled):
            r=simulate(data,expected,warmup,entry_after='09:15')
        self.assertEqual(len(r['days']),2)
        first,second=r['days']
        self.assertEqual(first['signal_time'],'09:15')
        self.assertEqual(first['entry_time'],'09:16')
        self.assertEqual(first['entry_price'],100.1)
        self.assertEqual(first['skipped_candle_time'],'09:16')
        self.assertEqual(first['exit_time'],'09:17')
        self.assertEqual(first['exit_reason'],'Target reached')
        self.assertIsNotNone(first['rsi'])
        self.assertIsNotNone(first['ma'])
        self.assertEqual(second['opening_capital'],first['closing_capital'])
        self.assertAlmostEqual(sum(t['net_pnl'] for t in r['days']),r['final_capital']-500000)
        prefix=indicator_series(data[warmup]['bars']+data[expected[0]]['bars'][:1])[-1]
        self.assertEqual({k:first[k] for k in prefix},prefix)

    def test_entry_after_0945_keeps_pre_cutoff_indicator_history(self):
        warmup,day='2025-11-04','2025-11-06'
        data={d:record(d) for d in [warmup,day]}
        # The 09:44 candle closes exactly at 09:45 and cannot enter.
        with patch('core.research.intraday_indicators.signal',
                   side_effect=lambda b,v:'long' if b['time'] in ('09:44','09:45','09:46') else None):
            r=simulate(data,[day],warmup)
        t=r['days'][0]
        self.assertEqual(t['signal_time'],'09:45')
        self.assertEqual(t['entry_time'],'09:46')
        self.assertEqual(t['skipped_candle_time'],'09:46')
        self.assertEqual(t['monitoring_from'],'09:47')
        prefix=indicator_series(data[warmup]['bars']+data[day]['bars'][:31])[-1]
        self.assertEqual({k:t[k] for k in prefix},prefix)
        # A signal before the cutoff must not be queued for a later entry.
        with patch('core.research.intraday_indicators.signal',
                   side_effect=lambda b,v:'long' if b['time']=='09:44' else None):
            self.assertEqual(simulate(data,[day],warmup)['trade_count'],0)

    def test_no_signal_and_missing_data_identity_fail(self):
        data={day:record(day) for day in ['2025-11-04','2025-11-06']}
        r=simulate(data,['2025-11-06'],'2025-11-04')
        self.assertEqual(r['trade_count'],0)
        self.assertEqual(r['final_capital'],500000)
        self.assertEqual(len(r['skipped']),1)
        data['2025-11-06']['bars'].pop()
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            simulate(data,['2025-11-06'],'2025-11-04')
        data['2025-11-06']['instrument']['isin']='WRONG'
        with self.assertRaisesRegex(ValueError,'wrong instrument'):
            simulate(data,['2025-11-06'],'2025-11-04')

    def test_short_closes_buy_and_cutoff_excludes_1514_signal(self):
        warmup,day='2025-11-04','2025-11-06'
        data={d:record(d,{'15:13':[100,100.1,99.8,99.9],
             '15:14':[100,102,98,100], '15:15':[99.7,103,98,100]}) for d in [warmup,day]}
        with patch('core.research.intraday_indicators.signal',
                   side_effect=lambda b,v:'short' if b['time']=='15:13' else None):
            r=simulate(data,[day],warmup)
        t=r['days'][0]
        self.assertEqual((t['entry_side'],t['exit_side']),('sell','buy'))
        self.assertEqual(t['entry_time'],'15:14')
        self.assertEqual(t['exit_time'],'15:15')
        self.assertEqual(t['exit_price'],99.7)
        self.assertEqual(t['exit_reason'],'Session exit')
        with patch('core.research.intraday_indicators.signal',
                   side_effect=lambda b,v:'short' if b['time']=='15:14' else None):
            self.assertEqual(simulate(data,[day],warmup)['trade_count'],0)

    def test_report_served_by_api_and_local_frontend(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.api.intraday import router
        from dashboard.shared import create_app
        report=json.loads((Path(__file__).resolve().parents[1]/'dashboard/reports/hdfcbank-rsi-ma-sar.json').read_text())
        app=FastAPI()
        app.include_router(router)
        for server in (app,create_app()):
            with TestClient(server) as client:
                response=client.get('/api/intraday/backtests/hdfcbank-rsi-ma-sar')
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json(),report)


if __name__=='__main__':
    unittest.main()
