import unittest
from datetime import datetime, timedelta

from core.portfolio.open_volatile_paper import advance, select_basket, usable, previous_close, quotes
import httpx
from dashboard.api.intraday2 import PRESETS, Settings


class OpenVolatileTests(unittest.TestCase):
    def setUp(self):
        self.config=dict(Settings(**dict(dict(PRESETS['open-volatile-fixed']['settings'],s5SlMode='timed',s5TargetPct=1,s5ReverseSecs=30),capital=100000,gapCapitalMode='per_stock')).model_dump(),stocks=['UP','DOWN'])
        self.clock=datetime.fromisoformat('2026-12-10T09:15:00+05:30')

    def quotes(self,clock,up=101,down=99):
        return {s:dict(last_price=p,prev_close_price=100,ohlc={'close':100},volume=100,
                       timestamp=str(int(clock.timestamp()*1000)),last_trade_time=str(int(clock.timestamp()*1000)))
                for s,p in [('UP',up),('DOWN',down)]}

    def test_immediate_entry_no_orb_wait_and_frozen_direction(self):
        before=self.clock-timedelta(seconds=30)
        state=advance(None,self.config,self.quotes(before),before,True,{})
        self.assertEqual(state['positions'],[])
        self.assertEqual(len(state['basket']),2)
        state=advance(state,self.config,self.quotes(self.clock,99,101),self.clock,True,{})
        self.assertEqual([(p['symbol'],p['side'],p['entryPrice']) for p in state['positions']],
                         [('UP','BUY',99),('DOWN','SELL',101)])
        self.assertEqual(state['positions'][0]['qty'],5050)

    def test_reverse_requires_elapsed_seconds_and_resets_on_recovery(self):
        state=advance(None,self.config,self.quotes(self.clock),self.clock,True,{})
        for second in range(1,30):
            c=self.clock+timedelta(seconds=second)
            state=advance(state,self.config,self.quotes(c,100.9),c,True,{})
        self.assertEqual(state['trades'],[])
        c=self.clock+timedelta(seconds=30)
        state=advance(state,self.config,self.quotes(c,101),c,True,{})
        self.assertNotIn('UP',state['reverseSince'])
        for second in range(31,62):
            c=self.clock+timedelta(seconds=second)
            state=advance(state,self.config,self.quotes(c,100.9),c,True,{})
        self.assertEqual(len(state['trades']),1)
        self.assertIn('Reverse Below',state['trades'][0]['exitReason'])
        self.assertEqual(state['trades'][0]['exitPrice'],100.9)
        self.assertEqual(state['counts']['UP'],1)

    def test_outage_and_stale_quote_cannot_satisfy_timer(self):
        state=advance(None,self.config,self.quotes(self.clock),self.clock,True,{})
        c=self.clock+timedelta(seconds=1)
        state=advance(state,self.config,self.quotes(c,100.9),c,True,{})
        c=self.clock+timedelta(seconds=40)
        state=advance(state,self.config,self.quotes(c,100.9),c,True,{})
        self.assertEqual(state['trades'],[])
        self.assertEqual(state['reverseSince']['UP'],c.isoformat())
        state=advance(state,self.config,self.quotes(self.clock),c+timedelta(seconds=1),True,{})
        self.assertEqual(state['reverseSince'],{})

    def test_target_and_squareoff_observed_fills_and_no_reentry(self):
        state=advance(None,self.config,self.quotes(self.clock),self.clock,True,{})
        c=self.clock+timedelta(seconds=1)
        state=advance(state,self.config,self.quotes(c,103),c,True,{})
        self.assertEqual(state['trades'][0]['exitPrice'],103)
        self.assertEqual(len(state['positions']),1)
        state=advance(state,self.config,self.quotes(c,103),c,False,{})
        self.assertEqual(len(state['positions']),1)
        c=self.clock.replace(hour=15,minute=15)
        state=advance(state,self.config,self.quotes(c,103),c,False,{})
        self.assertEqual(state['status'],'complete')
        self.assertIn('Square-Off',state['trades'][-1]['exitReason'])

    def test_scanner_and_daily_reset(self):
        q=self.quotes(self.clock)
        picks=select_basket(q,self.config,self.clock,{})
        self.assertEqual([p['symbol'] for p in picks],['UP','DOWN'])
        config=dict(self.config,rvolMode='opt_a',minRvol=4)
        self.assertEqual(select_basket(q,config,self.clock,{'UP':100000,'DOWN':100000}),[])
        late=self.clock.replace(hour=14)
        state=advance(None,self.config,self.quotes(late),late,True,{})
        self.assertEqual(state['positions'],[])

    def test_version4_locks_at_0914_and_preserves_legacy_sessions(self):
        early=self.clock.replace(minute=14,second=0)
        state=advance(None,self.config,self.quotes(early),early,True,{})
        self.assertEqual(len(state['basket']),2)
        self.assertEqual(state['positions'],[])
        legacy=dict(self.config,openScanStart='09:14:30')
        old=advance(None,legacy,self.quotes(early),early,True,{})
        self.assertEqual(old['basket'],[])
        frozen=advance(old,self.config,self.quotes(early),early,True,{})
        self.assertEqual(frozen['basket'],[])

    def test_today_auction_print_is_valid_at_0914_but_not_regular_session_fill(self):
        clock=self.clock.replace(minute=14)
        q=self.quotes(clock)['UP']
        q['last_trade_time']=str(int(clock.replace(minute=10).timestamp()*1000))
        self.assertTrue(usable(q,clock,True))
        q['timestamp']=str(int(self.clock.timestamp()*1000))
        self.assertFalse(usable(q,self.clock,False))
        q['last_trade_time']=str(int((clock-timedelta(days=1)).timestamp()*1000))
        self.assertFalse(usable(q,self.clock,True))

    def test_small_provider_clock_skew_is_accepted_but_future_or_stale_feed_is_not(self):
        q=self.quotes(self.clock)['UP']
        q['timestamp']=str(int((self.clock+timedelta(milliseconds=50)).timestamp()*1000))
        self.assertTrue(usable(q,self.clock))
        q['timestamp']=str(int((self.clock+timedelta(seconds=3)).timestamp()*1000))
        self.assertFalse(usable(q,self.clock))
        q['timestamp']=str(int((self.clock-timedelta(seconds=11)).timestamp()*1000))
        self.assertFalse(usable(q,self.clock))

    def test_previous_close_never_uses_current_ohlc_close(self):
        self.assertEqual(previous_close(dict(last_price=102,prev_close_price=100,ohlc={'close':102})),100)
        self.assertEqual(previous_close(dict(last_price=102,net_change=2,ohlc={'close':102})),100)
        with self.assertRaises(ValueError): previous_close(dict(last_price=102,ohlc={'close':102}))

    def test_fixed_stop_has_no_timer_and_long_short_thresholds_are_correct(self):
        for side,prior,adverse,stop,target in [('BUY',99,99.9,99.75,100.7),('SELL',101,100.1,100.25,99.3)]:
            with self.subTest(side=side):
                config=dict(Settings(**PRESETS['open-volatile-fixed']['settings']).model_dump(),stocks=['UP'])
                def q(clock,price):
                    ts=str(int(clock.timestamp()*1000))
                    return {'UP':dict(last_price=price,prev_close_price=prior,timestamp=ts,last_trade_time=ts)}
                state=advance(None,config,q(self.clock,100),self.clock,True,{})
                self.assertEqual(state['positions'][0]['slPrice'],stop)
                self.assertAlmostEqual(state['positions'][0]['target'],target)
                later=self.clock+timedelta(seconds=60)
                held=advance(state,config,q(later,adverse),later,True,{})
                self.assertEqual(len(held['positions']),1)
                self.assertEqual(held['reverseSince'],{})
                closed=advance(held,config,q(later,stop),later,True,{})
                self.assertEqual(closed['trades'][0]['exitReason'],'Stop Loss Hit')
                self.assertEqual(closed['trades'][0]['exitPrice'],stop)
                won=advance(state,config,q(later,target),later,True,{})
                self.assertEqual(won['trades'][0]['exitReason'],'Target Achieved')

    def test_realistic_quote_adapter_produces_nonzero_gaps(self):
        ts=str(int(self.clock.timestamp()*1000))
        def handler(request):
            self.assertEqual(request.url.path,'/v3/market-quote/quotes')
            return httpx.Response(200,json=dict(status='success',data={s:dict(instrument_token=s,last_price=p,
                prev_close_price=100,ohlc=dict(open=p,high=p,low=p,close=p),timestamp=ts,last_trade_time=ts,volume=100)
                for s,p in [('UP',102),('DOWN',98)]}))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            values=quotes(client,{'UP':{'key':'UP'},'DOWN':{'key':'DOWN'}},'unused')
        picks=select_basket(values,self.config,self.clock,{})
        self.assertEqual([(p['symbol'],p['side'],p['gap']) for p in picks],[('UP','BUY',2),('DOWN','SELL',-2)])


if __name__=='__main__': unittest.main()
