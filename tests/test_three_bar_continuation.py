import unittest

from core.research.three_bar_continuation import pattern, first_signal, execute, simulate, ISIN
from tests.test_intraday_target import session


class ThreeBarTests(unittest.TestCase):
    day = '2024-11-04'

    def data(self, short=False, extra=None):
        changes = {'09:15':[100,101.1,99.9,101],
                   '09:16':[101,101.05,100.6,100.7],
                   '09:17':[100.7,101.6,100.6,101.5],
                   '09:18':[101.5,102,101.4,101.8]}
        changes.update(extra or {})
        if short:
            changes = {t:[200-o,200-l,200-h,200-c] for t,(o,h,l,c) in changes.items()}
        record = session(self.day, changes)
        record['instrument'] = {'isin':ISIN}
        return record

    def test_mirrored_direction_and_no_lookahead_entry(self):
        for short in (False, True):
            bars = self.data(short)['bars']
            self.assertIsNone(first_signal(bars[:3]))
            e = first_signal(bars)
            self.assertEqual(e['index'],3)
            self.assertEqual(e['direction'],'short' if short else 'long')
            t = execute(bars,e,500000,1,0)
            self.assertEqual(t['entry_time'],'09:18')
            self.assertEqual(t['entry_price'],bars[3]['open'])
            self.assertTrue(t['target_hit'])
            self.assertAlmostEqual(t['gross_stock_return_pct'],.2)
            self.assertGreater(t['charges'],0)

    def test_reject_deep_pause_and_unconfirmed_third_bar(self):
        a,b,c = self.data()['bars'][:3]
        self.assertIsNone(pattern(a,dict(b,low=100.2),c))
        self.assertIsNone(pattern(a,b,dict(c,close=101)))
        self.assertIsNone(pattern(a,dict(b,close=b['open']),c))

    def test_one_trade_and_no_signal_day_and_accounting(self):
        a = self.data()
        day2 = '2024-11-05'
        b = session(day2)
        b['instrument'] = {'isin':ISIN}
        report = simulate({self.day:a,day2:b},[self.day,day2])
        self.assertEqual(len(report['trades']),1)
        self.assertEqual(report['skipped'][0]['reason'],'No qualifying three-bar pattern')
        self.assertAlmostEqual(report['final_capital']-500000,report['summary']['net_pnl'])
        self.assertEqual(report['by_direction']['short']['trades'],0)
        a['bars'].pop()
        with self.assertRaisesRegex(ValueError,'Unverified'):
            simulate({self.day:a},[self.day])

    def test_cutoff_ignores_later_minute_extremes(self):
        r = self.data(extra={'09:18':[101.5,101.5,101.4,101.5],
                             '15:15':[100,110,90,100]})
        bars = r['bars']
        t = execute(bars,first_signal(bars),500000,1,0)
        self.assertFalse(t['target_hit'])
        self.assertEqual(t['exit_reason'],'Session exit')
        self.assertEqual(t['exit_price'],100)
        self.assertEqual(t['exit_time'],'15:15')

    def test_execution_allowance_is_adverse_both_sides(self):
        for short in (False,True):
            bars = self.data(short)['bars']
            event = first_signal(bars)
            ideal = execute(bars,event,500000,1,0)
            adverse = execute(bars,event,500000,1,2)
            self.assertTrue(adverse['target_hit'])
            self.assertLess(adverse['gross_stock_return_pct'],ideal['gross_stock_return_pct'])
            self.assertAlmostEqual(adverse['entry_price'],ideal['entry_price']*(.9998 if short else 1.0002))

    def test_new_target_and_immediate_stop_mirrored(self):
        for short in (False, True):
            for bar, reason in [([101.5,102.1,101.4,102], 'Target reached'),
                                ([101.5,101.6,100.4,100.5], 'Stop loss'),
                                ([101.5,102.1,100.4,101.5], 'Stop loss')]:
                bars = self.data(short, {'09:18':bar})['bars']
                t = execute(bars,first_signal(bars),500000,1,0,target_pct=.5,stop_pct=1)
                self.assertEqual(t['exit_reason'],reason)
                self.assertEqual(t['exit_time'],'09:18')
                self.assertAlmostEqual(abs(t['target_price']/t['entry_price']-1)*100,.5)
                self.assertAlmostEqual(abs(t['stop_price']/t['entry_price']-1)*100,1)
                self.assertEqual(t['ambiguous_stop_target'],bar[1]==102.1 and bar[2]==100.4)

    def test_stop_gap_fills_at_open(self):
        for short in (False,True):
            bars = self.data(short, {'09:18':[101.5,101.6,101.4,101.5],
                                     '09:19':[99,99.5,98.5,99]})['bars']
            t = execute(bars,first_signal(bars),500000,1,0,target_pct=.5,stop_pct=1)
            self.assertEqual(t['exit_reason'],'Stop loss')
            self.assertEqual(t['exit_price'],bars[4]['open'])
            self.assertLess(t['gross_stock_return_pct'],-1)

    def test_invalid_target_and_stop(self):
        for config in ({'target_pct':0},{'stop_pct':0},{'stop_pct':float('nan')}):
            with self.assertRaises(ValueError):
                simulate({self.day:self.data()},[self.day],**config)

    def test_delayed_stop_boundary_and_activation_gap_both_directions(self):
        for short in (False, True):
            # Entry 09:18: all adverse moves through 10:17 must be ignored.
            for activation, expected_fill in [([101,101.1,100.4,100.5],None),
                                               ([99,99.5,98.5,99],99)]:
                bars = self.data(short, {'09:18':[101.5,101.6,100.4,101.5],
                                         '10:17':[99,99.5,98.5,99],
                                         '10:18':activation})['bars']
                t = execute(bars,first_signal(bars),500000,1,0,target_pct=.5,stop_pct=1,
                            stop_delay_minutes=60)
                self.assertEqual(t['stop_active_from'],'10:18')
                self.assertEqual(t['exit_time'],'10:18')
                self.assertEqual(t['exit_reason'],'Stop loss')
                self.assertAlmostEqual(t['exit_price'],t['stop_price'] if expected_fill is None
                                       else (200-expected_fill if short else expected_fill))

    def test_delayed_stop_does_not_remember_recovered_breach(self):
        for short in (False,True):
            bars = self.data(short, {'09:18':[101.5,101.6,100.4,101.5],
                                     '10:17':[101,101.1,100.4,101],
                                     '10:18':[101,101.1,100.9,101],
                                     '10:19':[101,102.1,100.9,102]})['bars']
            t = execute(bars,first_signal(bars),500000,1,0,target_pct=.5,stop_pct=1,
                        stop_delay_minutes=60)
            self.assertEqual(t['exit_reason'],'Target reached')
            self.assertEqual(t['exit_time'],'10:19')

    def test_target_remains_active_during_stop_delay(self):
        for short in (False,True):
            bars = self.data(short, {'09:18':[101.5,102.1,100.4,101.5]})['bars']
            t = execute(bars,first_signal(bars),500000,1,0,target_pct=.5,stop_pct=1,
                        stop_delay_minutes=60)
            self.assertEqual(t['exit_reason'],'Target reached')
            self.assertEqual(t['exit_time'],'09:18')
            self.assertFalse(t['ambiguous_stop_target'])

    def test_late_entry_kept_with_stop_after_cutoff(self):
        bars = self.data(extra={'15:15':[99,110,90,100]})['bars']
        event = dict(index=next(i for i,b in enumerate(bars) if b['time']=='14:30'),
                     direction='long',pattern_bars=bars[:3])
        t = execute(bars,event,500000,1,0,target_pct=.5,stop_pct=1,stop_delay_minutes=60)
        self.assertEqual(t['stop_active_from'],'15:30')
        self.assertEqual(t['exit_reason'],'Session exit')
        self.assertEqual(t['exit_price'],99)

    def test_invalid_delay(self):
        for delay in (-1,1.5,True,360):
            with self.assertRaises(ValueError):
                simulate({self.day:self.data()},[self.day],stop_delay_minutes=delay)

    def test_reverse_entries_keep_signal_and_use_opposite_target_stop(self):
        for short in (False,True):
            records = {self.day:self.data(short)}
            config = dict(target_pct=.5,stop_pct=1,stop_delay_minutes=60)
            original = simulate(records,[self.day],**config)['trades'][0]
            reversed_trade = simulate(records,[self.day],reverse_direction=True,**config)['trades'][0]
            self.assertEqual(reversed_trade['pattern_direction'],original['direction'])
            self.assertNotEqual(reversed_trade['direction'],original['direction'])
            self.assertEqual(reversed_trade['entry_time'],original['entry_time'])
            self.assertEqual(reversed_trade['raw_entry'],original['raw_entry'])
            self.assertEqual(reversed_trade['stop_active_from'],'10:18')
            sign = 1 if reversed_trade['direction']=='long' else -1
            self.assertAlmostEqual(reversed_trade['target_price']/reversed_trade['entry_price'],1+sign*.005)
            self.assertAlmostEqual(reversed_trade['stop_price']/reversed_trade['entry_price'],1-sign*.01)
            self.assertEqual(len(simulate(records,[self.day],reverse_direction=True,**config)['trades']),1)


if __name__ == '__main__':
    unittest.main()
