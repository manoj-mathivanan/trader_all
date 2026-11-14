from dataclasses import replace
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from core.research.intraday_data import IST
from core.research.intraday_ema_sar import Config, apply_stop_loss, planned_trades, setup, signal_events, simulate
from scripts.backtest_ema_sar_nifty50 import replay_capped, replay_shared


class EmaSarBacktestTests(unittest.TestCase):
    def test_minimum_body_filters_entries_but_preserves_holding_signals(self):
        config = Config(gap_pct=2.9, rsi_filter=False, colour_filter=False, min_entry_body_pct=.1)
        bars = [dict(time='09:31', close_time='09:33', open=100, close=100.05),
                dict(time='09:33', close_time='09:35', open=100, close=99.9),
                dict(time='09:35', close_time='09:37', open=100, close=100.1),
                dict(time='09:37', open=100)]
        values = [dict(ema=100, sar=sar, rsi=None) for sar in (96, 96, 104)]
        events = list(signal_events(bars, values, 0, config, 1))
        self.assertEqual([(time, entry, holding) for time, _, entry, _, holding, _ in events], [
            ('09:33', None, 'long'),
            ('09:35', 'long', 'long'),
            ('09:37', 'short', 'short'),
        ])

    def test_disabled_rsi_leaves_gap_and_colour_checks_active(self):
        config = Config(gap_pct=.3, rsi_filter=False)
        green = dict(open=100, close=101)
        red = dict(open=101, close=100)
        for rsi in (None, 30, 50, 70):
            self.assertEqual(setup(green, 100, rsi, 99.6, config)[0], 'long')
            self.assertEqual(setup(red, 100, rsi, 100.4, config)[0], 'short')
        self.assertEqual(setup(green, 100, 70, 99.8, config), (None, None))
        self.assertEqual(setup(red, 100, 30, 99.6, config), (None, None))

    def test_strict_gap_rsi_and_candle_colour(self):
        config = Config()
        green = dict(open=100, close=101)
        red = dict(open=101, close=100)
        self.assertEqual(setup(green, 100, 51, 99.79, config)[0], 'long')
        self.assertEqual(setup(red, 100, 49, 100.21, config)[0], 'short')
        for bar, rsi, sar in [(green, 51, 99.8), (red, 49, 100.2), (green, 50, 99),
                              (red, 50, 101), (red, 51, 99), (green, 49, 101),
                              (dict(open=100, close=100), 51, 99)]:
            self.assertEqual(setup(bar, 100, rsi, sar, config), (None, None))

    def test_independent_rsi_entry_and_exit_thresholds(self):
        config = Config(gap_pct=1.8, exit_gap_pct=.3, colour_filter=False,
                        long_entry_rsi=55, long_exit_rsi=45, short_exit_rsi=55)
        candle = dict(open=100, close=100)
        self.assertEqual(setup(candle, 100, 55, 98, config), (None, None))
        self.assertEqual(setup(candle, 100, 56, 98, config)[0], 'long')
        self.assertEqual(setup(candle, 100, 46, 99.6, config, holding=True)[0], 'long')
        self.assertEqual(setup(candle, 100, 45, 99.6, config, holding=True), (None, None))
        self.assertEqual(setup(candle, 100, 49, 102, config)[0], 'short')
        self.assertEqual(setup(candle, 100, 50, 102, config), (None, None))
        self.assertEqual(setup(candle, 100, 54, 100.4, config, holding=True)[0], 'short')
        self.assertEqual(setup(candle, 100, 55, 100.4, config, holding=True), (None, None))
        self.assertEqual(setup(candle, 100, 54, 100.2, config, holding=True), (None, None))

    def test_price_stop_uses_entry_minute_and_adverse_gap_open(self):
        plan = dict(direction='long', entry_time='10:01', entry_price=100, exit_time='10:05',
                    exit_price=100, exit_reason='Conditions failed')
        long_minutes = [dict(time='10:00', open=100, high=105, low=95),
                        dict(time='10:01', open=100, high=101, low=98.5)]
        long_exit = apply_stop_loss(plan, long_minutes, 1, 1.5)
        self.assertEqual((long_exit['exit_time'], long_exit['exit_price'], long_exit['exit_at_open']),
                         ('10:01', 98.5, False))
        short_minutes = [dict(time='10:01', open=100, high=101, low=99),
                         dict(time='10:02', open=103, high=104, low=102)]
        short_exit = apply_stop_loss(dict(plan, direction='short'), short_minutes, 1, 1.5)
        self.assertEqual((short_exit['exit_time'], short_exit['exit_price'], short_exit['exit_at_open']),
                         ('10:02', 103, True))
        at_exit = apply_stop_loss(plan, [dict(time='10:05', open=100, high=103, low=98)], 1, 1.5)
        self.assertEqual(at_exit['exit_reason'], 'Conditions failed')

    def test_lower_exit_gap_with_and_without_colour_filter(self):
        warmup, day = '2026-10-05', '2026-10-06'
        # Closing prices stay at 100 so the EMA is exactly 100 throughout.
        signals = {
            '09:15': (99, 98.5, 55), '09:16': (99, 97.5, 55), '09:17': (99, 98.5, 55),
            '09:18': (99, 99, 55), '09:19': (101, 103, 45), '09:20': (101, 101.5, 45),
            '09:21': (101, 101.5, 50), '09:22': (99, 97, 55), '09:23': (100, 98.5, 55),
        }

        def session(date):
            first = datetime.fromisoformat(date+'T09:15').replace(tzinfo=IST)
            bars = []
            for i in range(12):
                minute = first + timedelta(minutes=i)
                time = minute.strftime('%H:%M')
                open_price, _, _ = signals.get(time, (100, 100, 50))
                bars.append(dict(time=time, timestamp=int(minute.timestamp()*1000),
                                 open=open_price, high=max(open_price, 100),
                                 low=min(open_price, 100), close=100))
            return bars

        def indicators(bars, **_):
            values = []
            for bar in bars:
                _, sar, rsi = signals.get(bar['time'], (100, 100, 50))
                values.append(dict(sar=sar, rsi=rsi))
            return values

        config = Config(interval_minutes=1, ema_period=2, rsi_period=2, gap_pct=2, exit_gap_pct=1,
                        entry_after='09:15', exit_time='09:26')
        with patch('core.research.intraday_ema_sar.indicator_series', side_effect=indicators):
            trades, *_ = simulate({warmup: session(warmup), day: session(day)}, [day], config)
        self.assertEqual([(t['direction'], t['entry_time'], t['exit_time']) for t in trades], [
            ('long', '09:17', '09:19'),  # Exits on the exact 1% gap.
            ('short', '09:20', '09:22'),  # Exits on RSI equality while the gap is above 1%.
            ('long', '09:23', '09:24'),  # Exits on a doji while the gap is above 1%.
        ])

        signals['09:22'] = (101, 97, 55)  # The long setup candle is red.
        with patch('core.research.intraday_ema_sar.indicator_series', side_effect=indicators):
            sessions = {warmup: session(warmup), day: session(day)}
            unfiltered = replace(config, colour_filter=False)
            trades, *_ = simulate(sessions, [day], unfiltered)
            plans = {plan['entry_time']: plan for plan in planned_trades(sessions, [day], unfiltered)}
        self.assertEqual([(t['direction'], t['entry_time'], t['exit_time']) for t in trades], [
            ('long', '09:17', '09:19'),
            ('short', '09:20', '09:22'),
            ('long', '09:23', '09:25'),  # Enters after the red candle and holds through the doji.
        ])
        for trade in trades:
            self.assertEqual(plans[trade['entry_time']], {key: trade[key] for key in plans[trade['entry_time']]})

    def test_portfolio_daily_cap_ranks_simultaneous_entries_and_resets(self):
        first, second = '2026-10-05', '2026-10-06'
        config = Config(capital=500, leverage=5)
        stocks = [dict(stock=symbol, starting_capital=config.capital) for symbol in 'ABCDE']

        def plan(symbol, day, time, gap):
            return dict(stock=symbol, date=day, direction='long', gap_pct=gap,
                        entry_time=time, entry_price=100, exit_time='10:09', exit_price=101)

        plans = [plan('A', first, '10:01', 2.5), plan('A', first, '10:03', 8),
                 plan('E', first, '10:03', 2.5), plan('D', first, '10:03', 3),
                 plan('C', first, '10:03', 2.5), plan('B', first, '10:03', 2.5),
                 plan('E', second, '10:03', 2.5)]
        _, trades, curve = replay_capped(plans, stocks, [first, second], config, 4)
        self.assertEqual(sorted((t['date'], t['stock'], t['entry_time']) for t in trades), [
            (first, 'A', '10:01'), (first, 'B', '10:03'), (first, 'C', '10:03'), (first, 'D', '10:03'),
            (second, 'E', '10:03'),
        ])
        self.assertTrue(all(t['quantity'] == 24 for t in trades))
        self.assertAlmostEqual(curve[-1]['equity'], 2500 + sum(t['net_pnl'] for t in trades))

    def test_shared_pool_reserves_open_positions_and_settles_before_entry(self):
        day = '2026-10-05'
        config = Config(capital=500, leverage=5)
        stocks = [dict(stock=symbol, stock_name=symbol, input_sha256='') for symbol in 'ABCD']

        def plan(symbol, entry, exit_time, exit_price):
            return dict(stock=symbol, date=day, direction='long', gap_pct=2.5,
                        entry_time=entry, entry_price=100, exit_time=exit_time, exit_price=exit_price)

        plans = [plan('A', '10:01', '10:03', 75), plan('B', '10:01', '10:05', 130),
                 plan('C', '10:03', '10:09', 101), plan('D', '10:05', '10:09', 101)]
        _, trades, curve = replay_shared(plans, stocks, [day], config, slots=2, entry_limit=4)
        self.assertEqual([(t['stock'], t['quantity']) for t in trades], [('A', 24), ('B', 24), ('D', 27)])
        self.assertAlmostEqual(curve[0]['equity'], 1000)
        self.assertAlmostEqual(curve[-1]['equity'], 1000 + sum(t['net_pnl'] for t in trades))

    def test_intraminute_stop_does_not_release_cash_at_same_open(self):
        day = '2026-10-05'
        config = Config(capital=500)
        stocks = [dict(stock=symbol, stock_name=symbol, input_sha256='') for symbol in 'ABC']
        plans = [
            dict(stock='A', date=day, direction='long', gap_pct=3, entry_time='10:01', entry_price=100,
                 exit_time='10:01', exit_price=98.5, exit_at_open=False),
            dict(stock='B', date=day, direction='long', gap_pct=2, entry_time='10:01', entry_price=100,
                 exit_time='10:09', exit_price=101),
            dict(stock='C', date=day, direction='long', gap_pct=2, entry_time='10:03', entry_price=100,
                 exit_time='10:09', exit_price=101),
        ]
        _, trades, _ = replay_shared(plans, stocks, [day], config, slots=1, entry_limit=5)
        self.assertEqual([t['stock'] for t in trades], ['A', 'C'])

    def test_shared_risk_budget_counts_open_stops_and_losses_without_refilling_from_gains(self):
        first, second = '2026-10-05', '2026-10-06'
        config = Config(capital=500, leverage=5)
        stocks = [dict(stock=symbol, stock_name=symbol, input_sha256='') for symbol in 'ABCDE']

        def plan(stock, *, day=first, entry='10:01', exit='10:05', price=101):
            return dict(stock=stock, date=day, direction='long', gap_pct=2.5, entry_time=entry,
                        entry_price=100, stop_price=98.5, exit_time=exit, exit_price=price)

        plans = [plan('A', exit='10:03', price=96), plan('B', price=110), plan('C'),
                 plan('D', entry='10:07', exit='10:09'), plan('E', day=second)]
        _, per_trade, _ = replay_shared(plans, stocks, [first, second], config, slots=5, entry_limit=5,
                                        trade_risk_pct=.5)
        _, combined, _ = replay_shared(plans, stocks, [first, second], config, slots=5, entry_limit=5,
                                       trade_risk_pct=.5, daily_risk_pct=1)
        self.assertEqual([t['stock'] for t in per_trade], list('ABCDE'))
        self.assertTrue(all(t['planned_stop_risk'] <= 12.50 for t in per_trade if t['date'] == first))
        self.assertEqual([t['stock'] for t in combined], list('ABCE'))
        self.assertLess(combined[2]['quantity'], per_trade[2]['quantity'])
        self.assertLessEqual(sum(t['planned_stop_risk'] for t in combined[:3]), 25)
        self.assertLess(combined[0]['net_pnl'], -25)
        self.assertGreater(sum(t['net_pnl'] for t in combined[:3]), 0)

    def test_shared_sizing_caps_gains_and_scales_down_below_start(self):
        day = '2026-10-05'
        config = Config(capital=500, leverage=5)
        stocks = [dict(stock=symbol, stock_name=symbol, input_sha256='') for symbol in 'ABCD']
        plans = [dict(stock=stock, date=day, direction='long', gap_pct=2.5, entry_price=100,
                      entry_time=entry, exit_time=exit_time, exit_price=exit_price)
                 for stock, entry, exit_time, exit_price in [('A', '10:01', '10:03', 110),
                                                             ('B', '10:03', '10:05', 80),
                                                             ('C', '10:05', '10:07', 130),
                                                             ('D', '10:07', '10:09', 100)]]
        _, capped, curve = replay_shared(plans, stocks, [day], config, slots=1, entry_limit=5,
                                         cap_sizing_at_start=True)
        _, compounded, _ = replay_shared(plans, stocks, [day], config, slots=1, entry_limit=5)
        first, after_gain, after_loss, after_recovery = capped
        self.assertEqual(first['quantity'], 24)
        self.assertGreater(first['closing_capital'], 500)
        self.assertEqual(after_gain['quantity'], 24)
        self.assertGreater(compounded[1]['quantity'], after_gain['quantity'])
        self.assertLess(after_gain['closing_capital'], 500)
        self.assertLess(after_loss['quantity'], 24)
        self.assertGreater(after_loss['closing_capital'], 500)
        self.assertEqual(after_recovery['quantity'], 24)
        self.assertAlmostEqual(curve[-1]['equity'], 500 + sum(t['net_pnl'] for t in capped))

    def test_next_open_reverse_and_exit_at_exact_cutoff(self):
        def session(day):
            first = datetime.fromisoformat(day+'T09:15').replace(tzinfo=IST)
            bars = []
            for i in range(30):
                minute = first + timedelta(minutes=i)
                price = 100 + i
                bars.append(dict(time=minute.strftime('%H:%M'), timestamp=int(minute.timestamp()*1000),
                                 open=price, high=price+1, low=price, close=price+1))
            return bars

        warmup, day = '2026-10-05', '2026-10-06'
        signals = {'09:29': 'long', '09:31': 'long', '09:33': 'short', '09:37': 'long'}
        config = Config(ema_period=3, rsi_period=3, entry_after='09:31', exit_time='09:40')
        with patch('core.research.intraday_ema_sar.setup', side_effect=lambda bar, *_: (signals.get(bar['time']), 1)):
            trades, skipped, curve, _ = simulate({warmup: session(warmup), day: session(day)}, [day], config,
                                                 fill_factor=lambda _: 2)
        self.assertEqual([(t['direction'], t['entry_time'], t['exit_time'], t['exit_reason']) for t in trades], [
            ('long', '09:33', '09:35', 'Conditions failed'),
            ('short', '09:35', '09:37', 'Conditions failed'),
            ('long', '09:39', '09:40', 'Session exit'),
        ])
        self.assertEqual(trades[0]['entry_price'], 236)
        self.assertEqual(trades[-1]['exit_price'], 250)
        self.assertEqual(skipped, [])
        self.assertAlmostEqual(curve[-1]['equity'], config.capital + sum(t['net_pnl'] for t in trades))

        for boundary in ('09:34', '09:35'):
            with self.subTest(entry_before=boundary), patch(
                    'core.research.intraday_ema_sar.setup',
                    side_effect=lambda bar, *_: (signals.get(bar['time']), 1)):
                trades, *_ = simulate({warmup: session(warmup), day: session(day)}, [day],
                                      replace(config, entry_before=boundary))
                self.assertEqual([(t['direction'], t['entry_time'], t['exit_time']) for t in trades],
                                 [('long', '09:33', '09:35')])
