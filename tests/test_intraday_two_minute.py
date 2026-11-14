import json
from pathlib import Path
import unittest
from unittest.mock import patch

from core.research.intraday_two_minute import (
    ISIN, two_minutes, indicators, signal, wick_ratio, breakout_fill, trade_exit, simulate,
)
from tests.test_intraday_target import session


def record(day, changes=None):
    return {**session(day,changes),'instrument':{'isin':ISIN}}


def bar(time, o=100, h=100, l=100, c=100):
    return dict(time=time,open=o,high=h,low=l,close=c)


class TwoMinuteTests(unittest.TestCase):
    def test_session_anchor_ohlcv_and_exclude_final_partial(self):
        source=record('2025-11-06',{'09:15':[100,102,99,101],'09:16':[101,103,100,102]})['bars']
        bars=two_minutes(source)
        self.assertEqual(len(bars),187)
        self.assertEqual(bars[0],dict(date='2025-11-06',time='09:15',close_time='09:17',
            open=100,high=103,low=99,close=102,volume=2000))
        self.assertEqual(bars[-1]['time'],'15:27')
        self.assertEqual(bars[-1]['close_time'],'15:29')
        self.assertEqual(bars[15]['time'],'09:45')
        broken=source[:3]+source[4:]
        with self.assertRaisesRegex(ValueError,'nonconsecutive'):
            two_minutes(broken)

    def test_ema_seed_continuity_vwap_reset_and_causal_prefixes(self):
        bars=[dict(date='2025-11-04' if i<30 else '2025-11-06',
            open=100+i,high=102+i,low=99+i,close=100+i,volume=100) for i in range(40)]
        v=indicators(bars)
        self.assertIsNone(v[18]['ema'])
        self.assertEqual(v[19]['ema'],109.5)
        self.assertAlmostEqual(v[20]['ema'],110.5)
        self.assertAlmostEqual(v[30]['ema'],v[29]['ema']+2/21*(130-v[29]['ema']))
        self.assertAlmostEqual(v[30]['vwap'],(132+129+130)/3)
        self.assertEqual(v[30]['rsi'],100)
        for i in range(1,len(bars)):
            self.assertEqual(indicators(bars[:i]),v[:i])
        bars[0]['volume']=0
        self.assertIsNone(indicators(bars[:1])[0]['vwap'])

    @patch.dict('core.research.intraday_two_minute.CONFIG', {'wick_filter_enabled': True})
    def test_close_only_qualification_wick_boundary_and_rsi_strictness(self):
        b=bar('09:45',100,101,100,100.7)
        v=dict(rsi=56,ema=100.2,sar=99,vwap=100.5)
        self.assertAlmostEqual(wick_ratio(b),.3)
        self.assertEqual(signal(b,v),'long')
        self.assertIsNone(signal(b,{**v,'rsi':45}))
        self.assertIsNone(signal(b,{**v,'ema':b['close']}))
        self.assertIsNone(signal({**b,'close':100.6},v))
        red=bar('09:45',101,101,100,100.3)
        short=dict(rsi=44,ema=100.5,sar=102,vwap=100.6)
        self.assertEqual(signal(red,short),'short')
        self.assertIsNone(signal(red,{**short,'rsi':45}))
        self.assertIsNone(signal(bar('09:45'),v))

    def test_disabled_wick_filter_allows_large_wicks_both_directions(self):
        b=bar('09:55',690.25,690.95,689.5,690.9)
        v=dict(rsi=56.69,ema=689.54,sar=687.99,vwap=689.35)
        self.assertGreater(wick_ratio(b),.3)
        self.assertEqual(signal(b,v),'long')
        red=bar('09:55',690.9,692,689.5,690.25)
        short=dict(rsi=44,ema=691,sar=692,vwap=691.5)
        self.assertGreater(wick_ratio(red),.3)
        self.assertEqual(signal(red,short),'short')
        self.assertIsNone(signal(red,{**short,'rsi':45}))
        self.assertIsNone(signal({**b,'close':b['open']},v))
        with patch.dict('core.research.intraday_two_minute.CONFIG',{'wick_filter_enabled':True}):
            self.assertIsNone(signal(b,v))
            self.assertIsNone(signal(red,short))

    def test_later_breakout_fill_no_retrospective_entry_and_gaps(self):
        bars=[bar('09:45',100,101,99,100.8),bar('09:47',100,100.9,99.5,100),
              bar('09:49',100.5,101.1,100,101),bar('15:15')]
        self.assertEqual(breakout_fill(bars,0,'long'),(101,2,False))
        bars[2]=bar('09:49',101.5,102,101.3,101.7)
        self.assertEqual(breakout_fill(bars,0,'long'),(101.5,2,True))
        bars[2]=bar('09:49',98.5,98.8,98,98.2)
        self.assertEqual(breakout_fill(bars,0,'short'),(98.5,2,True))
        bars[2]=bar('09:49',100,100.9,99.5,100)
        self.assertIsNone(breakout_fill(bars,0,'long'))
        bars[-1]['high']=110
        self.assertIsNone(breakout_fill(bars,0,'long'))

    def test_skip_entry_and_following_candle_stop_first_and_gap(self):
        bars=[bar('15:01',100,105,95,100),bar('15:03',100,105,95,100),
              bar('15:05',100,101,99,100),bar('15:15')]
        for direction,target,stop in [('long',100.3,99.9),('short',99.7,100.1)]:
            self.assertEqual(trade_exit(bars,0,target,stop,direction),(stop,2,'Stop loss',True,'15:05'))
        bars[2]=bar('15:05',99,99.2,98,99)
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long'),(99,2,'Stop loss (gap)',False,'15:05'))
        bars[2]=bar('15:05',100,100.5,100,100.4)
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long'),(100.3,2,'Target reached',False,'15:05'))

    def test_cutoff_overrides_skip_ignores_cutoff_high_low(self):
        bars=[bar('15:13',100,101,99,100),bar('15:15',100.1,110,90,100)]
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long'),(100.1,1,'Session exit',False,'15:15'))

    def test_targets_active_and_stops_disabled_before_1500_both_directions(self):
        bars=[bar('10:01'),bar('10:03'),bar('10:05',100,101,99,100),bar('15:15')]
        for direction,target,stop in [('long',100.3,99.9),('short',99.7,100.1)]:
            self.assertEqual(trade_exit(bars,0,target,stop,direction),
                             (target,2,'Target reached',False,'10:05'))

    def test_exact_1500_boundary_ignores_prior_stop_and_checks_open(self):
        bars=[bar('14:55'),bar('14:57'),bar('14:59',100,101,98,100),
              bar('15:01',100,100.5,100,100.4),bar('15:15')]
        minutes=[bar('14:59',100,100.4,98,100.2),bar('15:00',99,101,98,100)]
        # Target reached in 14:59 before stop becomes active at 15:00.
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long',minute_bars=minutes),
                         (100.3,2,'Target reached',False,'14:59'))
        minutes[0]=bar('14:59',100,100.1,98,100)
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long',minute_bars=minutes),
                         (99,2,'Stop loss (gap)',False,'15:00'))
        # Pre-15:00 stop crossing does not trigger a retrospective exit.
        minutes[1]=bar('15:00',100,100.1,100,100)
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long',minute_bars=minutes),
                         (100.3,3,'Target reached',False,'15:01'))
        minutes[1]=bar('15:00',100,100.5,99,100)
        self.assertEqual(trade_exit(bars,0,100.3,99.9,'long',minute_bars=minutes),
                         (99.9,2,'Stop loss',True,'15:00'))
        with self.assertRaisesRegex(ValueError,'source minute'):
            trade_exit(bars,0,100.3,99.9,'long')

    def test_short_exact_1500_gap_and_post_activation_skip(self):
        bars=[bar('14:55'),bar('14:57'),bar('14:59',100,102,99,100),bar('15:15')]
        minutes=[bar('14:59',100,102,100,100),bar('15:00',101,102,100,101)]
        self.assertEqual(trade_exit(bars,0,99.7,100.1,'short',minute_bars=minutes),
                         (101,2,'Stop loss (gap)',False,'15:00'))
        bars=[bar('14:59'),bar('15:01',100,101,99,100),bar('15:03',100,101,99,100)]
        self.assertEqual(trade_exit(bars,0,99.7,100.1,'short'),
                         (100.1,2,'Stop loss',True,'15:03'))

    def test_trade_timing_capital_fees_compounding_and_no_early_queue(self):
        warmup='2025-11-04'
        expected=['2025-11-06','2025-11-07']
        changes={'09:45':[100,101,99.9,100.8],'09:46':[100.8,100.9,100.7,100.8],
                 '09:47':[101,101.2,99,101],'09:48':[101,101.2,100,101],
                 '09:49':[101,102,98,101],'09:50':[101,101.1,100,101],
                 '09:51':[101,101.8,100,101.5]}
        data={d:record(d,changes) for d in [warmup,*expected]}
        seen=[]
        def controlled(b,v):
            seen.append(b['time'])
            return 'long' if b['time']=='09:45' else None
        with patch('core.research.intraday_two_minute.signal',side_effect=controlled):
            r=simulate(data,expected,warmup)
        self.assertNotIn('09:43',seen)
        self.assertEqual(len(r['days']),2)
        t=r['days'][0]
        self.assertEqual((t['signal_time'],t['signal_close_time'],t['entry_time']),('09:45','09:47','09:47'))
        self.assertEqual((t['skipped_candle_time'],t['monitoring_from'],t['exit_time']),('09:49','09:51','09:51'))
        self.assertAlmostEqual(t['target_price'],101*1.003)
        self.assertEqual(t['stop_price'],99.9)
        self.assertEqual(t['exit_reason'],'Target reached')
        self.assertEqual(r['starting_capital'],100000)
        self.assertEqual(r['starting_buying_power'],500000)
        self.assertAlmostEqual(t['charges'],sum(t['fees'].values()))
        self.assertLessEqual(t['quantity']*t['entry_price']/5+t['charges'],100000)
        self.assertEqual(r['days'][1]['opening_capital'],t['closing_capital'])
        self.assertAlmostEqual(r['final_capital'],100000+sum(t['net_pnl'] for t in r['days']))
        prefix=indicators(two_minutes(data[warmup]['bars'])+two_minutes(data[expected[0]]['bars'])[:16])[-1]
        self.assertEqual({k:t[k] for k in prefix},prefix)

    def test_unfilled_order_zero_signals_and_validation(self):
        warmup,day='2025-11-04','2025-11-06'
        data={d:record(d,{'09:45':[100,200,99,101]}) for d in [warmup,day]}
        with patch('core.research.intraday_two_minute.signal',side_effect=lambda b,v:'long' if b['time']=='09:45' else None):
            r=simulate(data,[day],warmup)
        self.assertEqual(r['trade_count'],0)
        self.assertIn('not filled',r['skipped'][0]['reason'])
        with patch('core.research.intraday_two_minute.signal',return_value=None):
            r=simulate(data,[day],warmup)
        self.assertEqual(r['final_capital'],100000)
        data[day]['bars'].pop()
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            simulate(data,[day],warmup)

    def test_routes_serve_distinct_old_and_new_reports(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from dashboard.api.intraday import router
        from dashboard.shared import create_app
        app=FastAPI()
        app.include_router(router)
        root=Path(__file__).resolve().parents[1]
        for server in (app,create_app()):
            with TestClient(server) as client:
                for name in ('hdfcbank-rsi-ma-sar','hdfcbank-rsi-ema-sar-vwap-2m'):
                    r=json.loads((root/'dashboard/reports'/(name+'.json')).read_text())
                    response=client.get('/api/intraday/backtests/'+name)
                    self.assertEqual(response.status_code,200)
                    self.assertEqual(response.json(),r)


if __name__=='__main__':
    unittest.main()
