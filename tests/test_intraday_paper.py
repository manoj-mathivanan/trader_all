import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from pathlib import Path

from core.portfolio.intraday_paper import Engine, signal, aggregate, INTERVAL
from core.research.intraday_data import IST
from core.research import store, identity
from dashboard.api import intraday_paper as api


def instant(hour=9, minute=15, second=0):
    return datetime(2026, 11, 12, hour, minute, second, tzinfo=IST)


def stamp(*args):
    return int(instant(*args).timestamp()*1000)


class PaperTests(unittest.TestCase):
    def test_preopen_quotes_without_book_are_observations_only(self):
        from core.market_data import upstox_stream, MarketDataFeed_pb2 as proto
        response = proto.FeedResponse(type=proto.live_feed, currentTs=stamp(9,5))
        market = response.feeds['NSE_EQ|TEST'].fullFeed.marketFF
        market.ltpc.ltp = 100
        market.ltpc.ltt = stamp(9,5)
        market.ltpc.iep.value = 101
        raw = response.SerializeToString()
        self.assertEqual(upstox_stream.decode(raw)['quotes'], [])
        quote = upstox_stream.decode(raw, require_book=False)['quotes'][0]
        self.assertEqual(quote['indicative_price'], 101)
        engine = self.setup_engine()
        engine.tick(quote,stamp(9,5))
        self.assertEqual(engine.trades, [])
        self.assertIsNone(engine.stocks['NSE_EQ|TEST']['current'])

    def setup_engine(self, sign=1):
        engine = Engine(api.Config().model_dump())
        minutes=[]
        for i in range(27):
            p=100+sign*(i//3)
            minutes.append(dict(timestamp=stamp()+i*60000,open=p,high=p+.2,low=p-.2,close=p,volume=100))
        engine.seed(dict(key='NSE_EQ|TEST',symbol='TEST'),minutes,instant(9,42))
        return engine

    def tick(self, engine, price, ts, volume=10000, delay=0):
        engine.tick(dict(key='NSE_EQ|TEST',price=price,trade_timestamp=ts,volume=volume,previous_close=100),ts+delay)
        engine.rank_entries(ts+delay)

    def enter(self, sign=1):
        engine=self.setup_engine(sign)
        self.tick(engine,100+sign*10,stamp(9,42))
        self.tick(engine,100+sign*12,stamp(9,44,59),10100)
        self.assertEqual(engine.trades, [])
        self.tick(engine,100+sign*13,stamp(9,45),10110)
        self.assertEqual(len(engine.trades),1)
        return engine

    def test_long_next_open_size_target_charges_and_no_duplicate(self):
        engine=self.enter()
        trade=engine.trades[0]
        self.assertEqual(trade['entry_price'],113)
        self.assertEqual(trade['entry_time'],stamp(9,45))
        self.assertLessEqual(trade['qty']*113+trade['entry_charges'],100000)
        self.tick(engine,113.1,stamp(9,45,1),10120)
        self.assertEqual(len(engine.trades),1)
        self.tick(engine,114,stamp(9,45,2),10130)
        self.assertEqual(trade['exit_price'],114)
        self.assertAlmostEqual(trade['net_pnl'],trade['qty']-trade['charges'])
        self.assertTrue(trade['chart_bars'])
        self.tick(engine,115,stamp(9,47,59),10140)
        self.tick(engine,116,stamp(9,48),10150)
        self.assertEqual([fill['status'] for fill in engine.trades], ['closed', 'open'])
        self.assertEqual(engine.trades[1]['entry_time'],stamp(9,48))

    def test_short_target(self):
        engine=self.enter(-1)
        self.assertEqual(engine.trades[0]['side'],'sell')
        self.tick(engine,86,stamp(9,45,1),10120)
        self.assertEqual(engine.trades[0]['status'],'closed')
        self.assertGreater(engine.trades[0]['net_pnl'],0)

    def test_shared_pool_ranks_candidates_before_using_five_slots(self):
        engine = self.setup_engine()
        seed = engine.stocks.pop('NSE_EQ|TEST')
        from copy import deepcopy
        for index in range(12):
            key = f'NSE_EQ|STOCK{index}'
            engine.stocks[key] = dict(deepcopy(seed), symbol=f'STOCK{index}', key=key)
            for ts, price, volume in ((stamp(9,42),110,10000),(stamp(9,44,59),112+index,10100)):
                engine.tick(dict(key=key,price=price,trade_timestamp=ts,volume=volume),ts)
        boundary = stamp(9,45)
        for index in range(12):
            key = f'NSE_EQ|STOCK{index}'
            timestamp = boundary+index*100
            price = 113+index
            engine.tick(dict(key=key,price=price,trade_timestamp=timestamp,volume=10110+index,
                             previous_close=price/(1+(20-index)/100)),timestamp)
            engine.rank_entries(timestamp)
            if index < 11:
                self.assertEqual(engine.trades,[])
        self.assertEqual([trade['symbol'] for trade in engine.trades], [f'STOCK{i}' for i in (6,5,4,3,2)])
        notional = sum(t['entry_price']*t['qty'] for t in engine.trades)
        self.assertLessEqual(notional,500000)
        self.assertLessEqual(notional/5+sum(t['entry_charges'] for t in engine.trades),100000)
        self.assertEqual(engine.trades[0]['slot_budget'],100000)
        self.assertEqual(engine.decisions['STOCK1',boundary]['reason'],'outside_top_ten_volume')
        self.assertEqual(engine.decisions['STOCK11',boundary]['reason'],'outside_top_five_day_change')
        self.assertEqual(engine.decisions['STOCK6',boundary]['gap_rank'],1)

    def test_stop_waits_for_completed_candle(self):
        engine=self.enter()
        self.tick(engine,80,stamp(9,46),10120)
        self.assertEqual(engine.trades[0]['status'],'open')
        self.tick(engine,80,stamp(9,48),10130)
        self.assertEqual(engine.trades[0]['status'],'closed')
        self.assertIn('spread',engine.trades[0]['exit_reason'])

    def test_percentage_stop_uses_vwap_and_trade_direction(self):
        for sign in (1, -1):
            with self.subTest(sign=sign):
                engine = self.enter(sign)
                trade = engine.trades[0]
                price = trade['entry_price']
                self.assertAlmostEqual(trade['target'], price * (1 + sign * .003))
                for minute, spread in ((48, -.01), (51, -.02)):
                    def update_last_bar(bars):
                        bars[-1].update(vwap=100, ema9=100 + sign * spread)
                    with patch('core.portfolio.intraday_paper.indicators', side_effect=update_last_bar):
                        self.tick(engine, price, stamp(9,minute), 10200+minute)
                    self.assertEqual(trade['status'], 'open' if minute == 48 else 'closed')
                self.assertAlmostEqual(trade['exit_spread_pct'], -.02)

    def test_stale_ticks_pause_and_session_exit(self):
        engine=self.enter()
        self.tick(engine,115,stamp(9,46),10120,delay=6000)
        self.assertEqual(engine.trades[0]['status'],'open')
        engine.paused=True
        self.tick(engine,113,stamp(15,15),11000)
        self.assertEqual(engine.trades[0]['status'],'closed')
        self.assertIn('square-off',engine.trades[0]['exit_reason'])

    def test_incomplete_history_and_midbar_start_block_entries(self):
        engine=self.setup_engine()
        self.tick(engine,110,stamp(9,43))
        self.tick(engine,112,stamp(9,44,59),10100)
        self.tick(engine,113,stamp(9,45),10110)
        self.assertEqual(engine.trades,[])
        self.assertFalse(engine.stocks['NSE_EQ|TEST']['ready'])

    def test_entry_log_preserves_live_evidence(self):
        engine = self.enter()
        boundary = stamp(9,45)
        row = engine.decisions['TEST', boundary]
        self.assertEqual((row['reason'], row['signal_result']), ('entered', 'qualified'))
        self.assertEqual(row['trade_id'], engine.trades[0]['id'])
        engine.stocks['NSE_EQ|TEST']['bars'][-1]['ema9'] = 999
        engine.expire_entry_window(boundary, boundary+10001)
        self.assertNotEqual(row['signal_candle']['ema9'], 999)
        self.assertEqual(row['boundary_delay_ms'], 0)

    def test_daily_schedule_closes_positions_and_keeps_charting(self):
        early = Engine(api.Config().model_dump())
        early.seed(dict(key='NSE_EQ|TEST',symbol='TEST'),[],instant(9,15))
        self.tick(early,100,stamp(9,15))
        self.tick(early,101,stamp(9,18),10100)
        self.assertEqual(early.stocks['NSE_EQ|TEST']['bars'][0]['timestamp'],stamp(9,15))
        self.assertEqual(early.decisions['TEST',stamp(9,18)]['reason'],'before_entry_start')
        engine = self.enter()
        trade = engine.trades[0]
        engine.square_off(stamp(14,45))
        self.assertEqual(trade['status'], 'closed')
        self.assertEqual(trade['exit_time'], stamp(14,45))
        self.assertEqual(trade['exit_quote_time'], stamp(9,45))
        self.assertEqual(trade['exit_price'], trade['entry_price'])
        self.tick(engine,118,stamp(15,27),11000)
        stock = engine.stocks['NSE_EQ|TEST']
        self.assertEqual(stock['current']['timestamp'], stamp(15,27))
        self.assertEqual(len(engine.trades),1)
        engine.finish_session(stamp(15,30))
        self.assertIsNone(stock['current'])
        self.assertEqual(stock['bars'][-1]['timestamp'], stamp(15,27))
        self.assertFalse(api.during_session(instant(15,30)))

    def test_entry_log_distinguishes_late_stale_and_missing_ticks(self):
        boundary = stamp(9,45)
        for offset, age, reason in ((6000,0,'late_first_tick'), (0,6000,'stale_tick'), (None,0,'no_fresh_tick')):
            with self.subTest(reason=reason):
                engine = self.setup_engine()
                self.tick(engine,110,stamp(9,42))
                self.tick(engine,112,stamp(9,44,59),10100)
                if offset is not None:
                    self.tick(engine,113,boundary+offset,10110,delay=age)
                engine.expire_entry_window(boundary,boundary+10001)
                row = engine.decisions['TEST', boundary]
                self.assertEqual(row['reason'],reason)
                self.assertEqual(row['boundary_delay_ms'],offset)
                self.assertEqual(engine.trades,[])

    def test_rule_boundaries_and_ha_confirmation(self):
        bar=dict(open=100,close=102,high=103,low=99,ema9=100.8,vwap=100,ha_close=101,complete=True,timestamp=0)
        self.assertEqual(signal(bar)['side'],'buy')
        bar['ema9']=100.81
        self.assertIsNone(signal(bar))
        bar.update(open=101,close=101)
        self.assertIsNone(signal(bar))

    def test_missing_minute_does_not_make_complete_bar(self):
        rows=[dict(timestamp=stamp()+n*60000,open=100,high=100,low=100,close=100,volume=10) for n in (0,2)]
        self.assertEqual(aggregate(rows),[])

    def test_saved_state_is_private_and_preserves_trade(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(store,'DATA',Path(directory)), patch.object(store,'database_enabled',return_value=False):
            with identity.scope(dict(username='one')):
                api.configure(api.Config())
                data=api.saved()
                data['trades']=self.enter().trades
                store.write(api.KEY,data)
                self.assertEqual(len(api.state()['trades']),1)
                updated = api.configure(api.Config(target_pct=1.2, min_gap_pct=.3, stop_spread_pct=.04))
                trade = updated['trades'][0]
                self.assertAlmostEqual(trade['target'], trade['entry_price'] * 1.012)
                self.assertEqual(api.saved()['config']['stop_spread_pct'], .04)
            with identity.scope(dict(username='two')):
                self.assertEqual(api.state()['trades'],[])


if __name__=='__main__':
    unittest.main()
