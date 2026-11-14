import unittest
from core.research.inside_bar import first_breakout,inside,simulate,trade,vwap_allows
from tests.test_intraday_target import session


class InsideBarTests(unittest.TestCase):
    day = '2024-11-04'

    def data(self,extra=None):
        changes={'09:15':[100,101,99,100], '09:16':[100,100.5,99.5,100]}
        changes.update(extra or {})
        return session(self.day,changes)

    def test_strict_wicks_and_no_signal_candle_entry(self):
        r=self.data({'09:17':[100,101.1,100,101]})
        bars=r['bars']
        self.assertTrue(inside(bars[0],bars[1]))
        self.assertFalse(inside(bars[0],dict(bars[1],high=101)))
        self.assertIsNone(first_breakout(bars[:2]))
        e=first_breakout(bars)
        self.assertEqual(e['direction'],'long')
        self.assertEqual(e['index'],2)
        self.assertEqual(e['raw_entry'],101)

    def test_both_boundaries_are_ambiguous_but_gap_decides_first(self):
        r=self.data({'09:17':[100,102,98,100]})
        self.assertTrue(first_breakout(r['bars'])['ambiguous'])
        r=self.data({'09:17':[101.5,102,98,100]})
        e=first_breakout(r['bars'])
        self.assertFalse(e['ambiguous'])
        self.assertEqual(e['direction'],'long')
        self.assertEqual(e['raw_entry'],101.5)

    def test_latest_completed_inside_bar_replaces_armed_range(self):
        r=self.data({'09:17':[100,100.4,99.6,100], '09:18':[100,100.6,99.8,100.5]})
        e=first_breakout(r['bars'])
        self.assertEqual(e['index'],3)
        self.assertEqual(e['signal_time'],'09:17')
        self.assertEqual(e['raw_entry'],100.5)

    def test_long_short_entry_minute_targets_and_fee_legs(self):
        for direction,bar in [('long',[100,101.4,100,101]),('short',[100,100,98.6,99])]:
            r=self.data({'09:17':bar})
            e=first_breakout(r['bars'])
            t=trade(r['bars'],e,500000,5,0)
            self.assertEqual(t['direction'],direction)
            self.assertTrue(t['target_hit'])
            self.assertEqual(t['holding_minutes'],0)
            self.assertAlmostEqual(t['gross_pnl'],t['entry_price']*t['quantity']*.002)
            self.assertAlmostEqual(t['fees']['stt'],(t['entry_price'] if direction=='short' else t['exit_price'])*t['quantity']*.00025)
            self.assertAlmostEqual(t['opening_capital']+t['net_pnl'],t['closing_capital'])

    def test_timeout_at_open_and_no_later_target_lookahead(self):
        r=self.data({'09:17':[100,101.1,100,101],
                     '12:17':[100,105,99,100]})
        t=trade(r['bars'],first_breakout(r['bars']),500000,5,0)
        self.assertFalse(t['target_hit'])
        self.assertEqual(t['exit_time'],'12:17')
        self.assertEqual(t['exit_price'],100)
        self.assertEqual(t['exit_reason'],'three_hours')

    def test_cutoff_open_target_and_execution_allowance(self):
        r=self.data({'09:17':[100,101.1,100,101], '12:17':[102,102,102,102]})
        e=first_breakout(r['bars'])
        a=trade(r['bars'],e,500000,5,0)
        b=trade(r['bars'],e,500000,5,2)
        self.assertTrue(a['target_hit'])
        self.assertGreater(b['entry_price'],a['entry_price'])
        self.assertAlmostEqual(b['exit_price'],b['target_price']*.9998)
        e={**e,'index':350}
        t=trade(r['bars'],e,500000,5,0)
        self.assertEqual(t['exit_time'],'15:15')
        self.assertEqual(t['exit_reason'],'day_cutoff')

    def test_validation_compounding_ambiguity_and_one_trade_per_day(self):
        a=self.data({'09:17':[100,101.4,100,101]})
        second='2024-11-05'
        b=session(second,{'09:15':[100,101,99,100], '09:16':[100,100.5,99.5,100],
                          '09:17':[100,100,98.6,99]})
        r=simulate({self.day:a,second:b},[self.day,second],execution_bps=0)
        self.assertEqual(len(r['trades']),2)
        self.assertEqual(r['trades'][0]['closing_capital'],r['trades'][1]['opening_capital'])
        self.assertAlmostEqual(sum(t['net_pnl'] for t in r['trades']),r['final_capital']-r['starting_capital'])
        self.assertEqual(r['by_direction']['long']['trades'],1)
        self.assertEqual(r['by_direction']['short']['trades'],1)
        r=simulate({self.day:self.data({'09:17':[100,102,98,100]})},[self.day])
        self.assertEqual(r['trades'],[])
        self.assertIn('unknown',r['skipped'][0]['reason'])
        a['bars'].pop()
        with self.assertRaisesRegex(ValueError,'Incomplete'):
            simulate({self.day:a},[self.day])
        with self.assertRaisesRegex(ValueError,'Missing'):
            simulate({},[self.day])

    def event(self):
        return dict(direction='long',index=10,raw_entry=100,signal_time='09:24',
                    mother_high=100,mother_low=99.8)

    def test_short_holding_limit_uses_cutoff_open_only(self):
        bars=session(self.day,{'09:30':[99.9,102,99,100]})['bars']
        t=trade(bars,self.event(),500000,5,0,holding_minutes=5)
        self.assertEqual(t['exit_reason'],'time_limit')
        self.assertEqual(t['exit_price'],99.9)
        self.assertEqual(t['holding_minutes'],5)

    def test_failed_breakout_close_exits_next_open(self):
        bars=session(self.day,{'09:25':[100,100.1,99.9,99.95],
                               '09:26':[99.9,100,99.9,100]})['bars']
        t=trade(bars,self.event(),500000,5,0,failed_breakout=True)
        self.assertEqual(t['exit_reason'],'failed_breakout')
        self.assertEqual(t['exit_time'],'09:26')
        self.assertEqual(t['exit_price'],99.9)
        # A target touch happens before the completed-candle rejection exit.
        bars[10]['high']=100.3
        t=trade(bars,self.event(),500000,5,0,failed_breakout=True)
        self.assertEqual(t['exit_reason'],'target')

    def test_stop_target_ambiguity_and_gap_stop(self):
        bars=session(self.day,{'09:25':[100,100.3,99.7,100]})['bars']
        t=trade(bars,self.event(),500000,5,0,stop_pct=.1)
        self.assertEqual(t['exit_reason'],'stop')
        self.assertTrue(t['ambiguous_stop_target'])
        self.assertAlmostEqual(t['exit_price'],99.9)
        bars=session(self.day,{'09:26':[99,99,99,99]})['bars']
        t=trade(bars,self.event(),500000,5,0,stop_pct=.1)
        self.assertEqual(t['exit_price'],99)
        self.assertEqual(t['exit_reason'],'stop')
        # Short stops fill above entry, not below it.
        bars=session(self.day,{'09:26':[101,101,101,101]})['bars']
        t=trade(bars,{**self.event(),'direction':'short'},500000,5,0,stop_pct=.1)
        self.assertEqual(t['exit_price'],101)
        self.assertEqual(t['exit_reason'],'stop')

    def test_vwap_direction_slope_and_no_current_minute_leak(self):
        bars=session(self.day)['bars']
        for i in range(7):
            for key in ('open','high','low','close'):
                bars[i][key]=100+i*.01
        e={**self.event(),'index':7,'raw_entry':100.2}
        self.assertTrue(vwap_allows(bars,e,'slope'))
        self.assertFalse(vwap_allows(bars,{**e,'direction':'short'},'price'))
        bars[7].update(high=999,low=1,close=999,volume=1e12)
        self.assertTrue(vwap_allows(bars,e,'slope'))
        self.assertFalse(vwap_allows(bars,{**e,'index':3},'slope'))

    def test_entry_minute_stop_sensitivity_is_explicit_and_optimistic(self):
        bars=session(self.day,{'09:25':[100,100.3,99.7,100]})['bars']
        pessimistic=trade(bars,self.event(),500000,5,0,stop_pct=.1)
        optimistic=trade(bars,self.event(),500000,5,0,stop_pct=.1,stop_entry_mode='next_minute')
        self.assertEqual(pessimistic['exit_reason'],'stop')
        self.assertEqual(optimistic['exit_reason'],'target')
        self.assertTrue(optimistic['entry_minute_stop_uncertain'])

    def test_filter_rejection_retains_cash_without_later_entry(self):
        data=self.data({'09:17':[100,101.4,100,101]})
        r=simulate({self.day:data},[self.day],vwap_filter='slope')
        self.assertEqual(r['trades'],[])
        self.assertIn('VWAP',r['skipped'][0]['reason'])
        r=simulate({self.day:data},[self.day],min_completed_bars=6)
        self.assertEqual(r['trades'],[])
        self.assertIn('warmup',r['skipped'][0]['reason'])
        for config in ({'holding_minutes':0},{'stop_pct':0},{'vwap_filter':'future'},
                       {'stop_entry_mode':'best'},{'min_completed_bars':-1}):
            with self.assertRaises(ValueError):
                simulate({self.day:data},[self.day],**config)

    def test_confirmed_breakout_uses_next_open_not_breakout_price(self):
        bars=self.data({'09:17':[100,101.3,98.9,101.1],
                        '09:18':[101.2,101.4,101.1,101.3]})['bars']
        self.assertTrue(first_breakout(bars)['ambiguous'])
        e=first_breakout(bars,'confirmed')
        self.assertEqual(e['direction'],'long')
        self.assertEqual(e['index'],3)
        self.assertEqual(e['raw_entry'],101.2)
        self.assertEqual(e['confirmation_time'],'09:17')
        self.assertIsNone(first_breakout(bars[:3],'confirmed'))
        t=trade(bars,e,500000,5,0)
        self.assertEqual(t['entry_time'],'09:18')
        self.assertGreater(t['entry_time'],t['confirmation_time'])

    def test_confirmed_close_inside_does_not_enter_and_short_close_selects_short(self):
        bars=self.data({'09:17':[100,101.3,99.5,100]})['bars']
        self.assertIsNone(first_breakout(bars[:3],'confirmed'))
        bars=self.data({'09:17':[100,101.3,98.8,98.9],
                        '09:18':[98.8,99,98.5,98.7]})['bars']
        e=first_breakout(bars,'confirmed')
        self.assertEqual(e['direction'],'short')
        self.assertEqual(e['raw_entry'],98.8)

    def test_direction_filter_keeps_opposite_day_in_cash(self):
        data=self.data({'09:17':[100,101.4,100,101]})
        r=simulate({self.day:data},[self.day],direction_filter='short')
        self.assertEqual(r['trades'],[])
        self.assertEqual(r['final_capital'],500000)
        self.assertIn('opposite',r['skipped'][0]['reason'])
        r=simulate({self.day:data},[self.day],direction_filter='long')
        self.assertEqual(len(r['trades']),1)

    def test_matched_confirmation_preserves_original_direction_and_filter_time(self):
        bars=self.data({'09:17':[100,101.3,99.5,101.1],
                        '09:18':[101.2,101.4,101,101.3]})['bars']
        original=first_breakout(bars)
        matched=first_breakout(bars,'matched_confirmed')
        self.assertEqual(matched['direction'],original['direction'])
        self.assertEqual(matched['filter_event'],original)
        self.assertEqual(matched['index'],original['index']+1)
        self.assertEqual(matched['raw_entry'],101.2)
        bars[2]['close']=100
        self.assertTrue(first_breakout(bars,'matched_confirmed')['confirmation_rejected'])

    def test_matched_confirmation_skips_unconfirmed_first_opportunity(self):
        data=self.data({'09:17':[100,101.3,99.5,100]})
        r=simulate({self.day:data},[self.day],entry_mode='matched_confirmed')
        self.assertEqual(r['trades'],[])
        self.assertIn('did not confirm',r['skipped'][0]['reason'])

    def test_configurable_target_changes_exit_not_entry_for_both_sides(self):
        for direction,changes in (
                ('long',{'09:25':[100,100.3,100,100.2],'09:26':[100.2,100.6,100.2,100.5]}),
                ('short',{'09:25':[100,100,99.7,99.8],'09:26':[99.8,99.8,99.4,99.5]})):
            bars=session(self.day,changes)['bars']
            event={**self.event(),'direction':direction}
            a=trade(bars,event,500000,5,0,target_pct=.2)
            b=trade(bars,event,500000,5,0,target_pct=.5)
            self.assertEqual(a['exit_time'],'09:25')
            self.assertEqual(b['exit_time'],'09:26')
            self.assertEqual(a['entry_price'],b['entry_price'])
            self.assertAlmostEqual(b['gross_stock_return_pct'],.5)
        for target in (0,-1,100,float('nan')):
            with self.assertRaises(ValueError):
                simulate({self.day:self.data()},[self.day],target_pct=target)


if __name__=='__main__':
    unittest.main()
