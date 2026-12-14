import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import patch

from core.portfolio import open_volatile_paper as volatile
from dashboard.api.intraday2 import PRESETS, Settings


class IndependentVariantTests(unittest.TestCase):
    def setUp(self):
        self.clock=datetime.fromisoformat('2026-12-10T09:15:00+05:30')
        self.stocks=['UP','UP2','DOWN','DOWN2']

    def quotes(self,clock,up=101):
        ts=str(int(clock.timestamp()*1000))
        return {s:dict(last_price=p,prev_close_price=100,ohlc={'close':100},volume=100,timestamp=ts,last_trade_time=ts)
                for s,p in zip(self.stocks,[up,102,99,98])}

    def config(self,seconds):
        return dict(Settings(**dict(PRESETS['open-volatile-fixed']['settings'],s5SlMode='timed',s5TargetPct=1,s5ReverseSecs=seconds)).model_dump(),stocks=self.stocks)

    def test_four_slots_share_two_lakh_per_variant(self):
        for seconds in (10,20,30):
            config=self.config(seconds)
            state=volatile.advance(None,config,self.quotes(self.clock),self.clock,True,{})
            self.assertEqual(len(state['positions']),4)
            self.assertEqual(state['summary']['equity'],200000)
            for t in state['positions']:
                self.assertLessEqual(t['qty']*t['entryPrice']/5,50000)
            self.assertLessEqual(sum(t['qty']*t['entryPrice']/5 for t in state['positions']),200000)
            self.assertGreater(sum(t['qty']*t['entryPrice']/5 for t in state['positions']),199900)

    def test_same_entry_different_exit_timers_and_no_cross_variant_state(self):
        configs={n:self.config(n) for n in (10,20,30)}
        states={n:volatile.advance(None,c,self.quotes(self.clock),self.clock,True,{}) for n,c in configs.items()}
        self.assertEqual(states[10]['positions'],states[20]['positions'])
        self.assertEqual(states[20]['positions'],states[30]['positions'])
        for second in range(1,32):
            now=self.clock+timedelta(seconds=second)
            for n in configs: states[n]=volatile.advance(states[n],configs[n],self.quotes(now,100.9),now,True,{})
            for n in configs:
                exits=[t for t in states[n]['trades'] if t['symbol']=='UP']
                self.assertEqual(bool(exits),second>=n+1)
        for n in configs:
            exit=next(t for t in states[n]['trades'] if t['symbol']=='UP')
            self.assertEqual(exit['exitObservedAt'],(self.clock+timedelta(seconds=n+1)).isoformat())
            self.assertEqual(states[n]['config']['capital'],200000)
            self.assertEqual(states[n]['counts']['UP'],1)

    def test_missing_stock_slot_remains_unallocated(self):
        config=self.config(10)
        q=self.quotes(self.clock);q['DOWN2']['last_price']=100
        state=volatile.advance(None,config,q,self.clock,True,{})
        self.assertEqual(len(state['positions']),3)
        self.assertLessEqual(sum(t['qty']*t['entryPrice']/5 for t in state['positions']),150000)

    def test_variants_share_one_quote_snapshot_in_a_poll_cycle(self):
        db={}
        items={s:dict(symbol=s,key=s,isin=s) for s in self.stocks}
        for n in (10,20,30):
            db[f'live/intraday2/paper/fifo-gap-{n}s']=dict(enabled=True,config=self.config(n),items=items)
        def read(name,default=None): return deepcopy(db.get(name,default))
        def write(name,value): db[name]=deepcopy(value)
        cache={}
        with patch.object(volatile.store,'read',side_effect=read),patch.object(volatile.store,'write',side_effect=write), \
             patch.object(volatile,'quotes',return_value=self.quotes(self.clock)) as fetch,patch.object(volatile,'datetime') as dt:
            dt.now.return_value=self.clock
            for n in (10,20,30):
                preset=f'fifo-gap-{n}s'
                volatile.tick(preset,db[f'live/intraday2/paper/{preset}'],self.clock,'unused',None,quote_cache=cache)
        self.assertEqual(fetch.call_count,1)
        positions=[db[f'live/intraday2/paper/fifo-gap-{n}s/sessions/2026-12-10']['positions'] for n in (10,20,30)]
        self.assertEqual(positions[0],positions[1])
        self.assertEqual(positions[1],positions[2])


if __name__=='__main__':unittest.main()
