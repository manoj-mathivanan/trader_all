import unittest
from copy import deepcopy
from datetime import datetime
from unittest.mock import patch
from core.portfolio.orb_quote_paper import mark_exits, merge_observed


class QuoteExitTests(unittest.TestCase):
    def setUp(self):
        self.clock=datetime.fromisoformat('2026-12-10T09:46:01+05:30')
        self.pos=dict(symbol='INFY',entryTime='2026-12-10 09:45',entryPrice=100,qty=20,
                      side='BUY',slPrice=99,target=101,date='2026-12-10')
        self.record=dict(config=dict(capital=100000,s2SlMode='st_flip'),positions=[self.pos],trades=[],status='running')

    def quotes(self,price):
        ts=str(int(self.clock.timestamp()*1000))
        return {'INFY':dict(last_price=price,prev_close_price=100,ohlc={'close':100},timestamp=ts,last_trade_time=ts)}

    def test_targets_do_not_wait_for_candles_and_use_observed_fill(self):
        r=mark_exits(self.record,self.quotes(102),{},self.clock)
        self.assertEqual(r['positions'],[])
        self.assertEqual(r['trades'][0]['exitPrice'],102)
        self.assertEqual(r['trades'][0]['exitReason'],'Target Achieved')
        self.assertEqual(r['trades'][0]['grossPnl'],40)

    def test_fixed_stop_mode_disables_supertrend_flip(self):
        self.record['config']['s2SlMode']='fixed_pct'
        r=mark_exits(self.record,self.quotes(100),{'INFY':{'stDir':-1}},self.clock)
        self.assertEqual(len(r['positions']),1)
        r=mark_exits(r,self.quotes(98),{},self.clock)
        self.assertEqual(r['trades'][0]['exitReason'],'Stop Loss Hit')
        self.assertEqual(r['trades'][0]['exitPrice'],98)

    def test_flip_mode_and_short_direction(self):
        r=mark_exits(self.record,self.quotes(100),{'INFY':{'stDir':-1}},self.clock)
        self.assertEqual(r['trades'][0]['exitReason'],'Supertrend Flip')
        self.pos.update(side='SELL',slPrice=101,target=99)
        r=mark_exits(self.record,self.quotes(98),{},self.clock)
        self.assertEqual(r['trades'][0]['grossPnl'],40)

    def test_no_stale_quote_exit_and_squareoff_priority(self):
        q=self.quotes(102);q['INFY']['last_trade_time']='0'
        self.assertEqual(len(mark_exits(self.record,q,{},self.clock)['positions']),1)
        self.clock=self.clock.replace(hour=15,minute=15)
        r=mark_exits(self.record,self.quotes(102),{},self.clock)
        self.assertEqual(r['status'],'complete')
        self.assertIn('Square-Off',r['trades'][0]['exitReason'])

    def test_refresh_or_race_cannot_resurrect_closed_position(self):
        observed=mark_exits(self.record,self.quotes(102),{},self.clock)
        refreshed=merge_observed(deepcopy(self.record),observed)
        self.assertEqual(refreshed['positions'],[])
        self.assertEqual(refreshed['trades'],observed['trades'])
        again=merge_observed(refreshed,observed)
        self.assertEqual(len(again['trades']),1)

    def test_paper_start_accepts_fixed_stop_without_changing_preset(self):
        from core.research import identity
        from dashboard.api import intraday2 as api
        with identity.scope({'username':'manoj'}), patch.object(api,'selected_items',return_value={'INFY':{'isin':'TEST'}}), \
             patch.object(api.data,'coverage',return_value={'TEST':('2025-01-01','2026-12-08')}), \
             patch.object(api.paper,'enable',return_value={}) as enable:
            api.paper_start(api.PaperRequest(preset='orb-gap-top2',stocks=['INFY'],s2SlMode='fixed_pct',s2SlPct=.5))
        settings=enable.call_args.args[1]
        self.assertEqual(settings['s2SlMode'],'fixed_pct')
        self.assertEqual(settings['s2SlPct'],.5)
        self.assertEqual(api.PRESETS['orb-gap-top2']['settings']['s2SlMode'],'st_flip')


if __name__=='__main__':unittest.main()
