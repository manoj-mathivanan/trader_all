"""Independent EMA9/VWAP paper ledger. This module has no order transport."""
import math
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

from core.execution.upstox import equity_charges
from core.research.intraday_data import IST

INTERVAL = 180000
ENTRY_WINDOW = 5000
MAX_QUOTE_AGE = 5000
CHART_START = '09:15'
ENTRY_START = '09:30'
SQUARE_OFF = '14:45'
SESSION_END = '15:30'
PAPER_CAPITAL = 100000
LEVERAGE = 5
MAX_POSITIONS = 5


def day_change(price, previous_close):
    if price is None or not previous_close or previous_close <= 0:
        return None
    return (price / previous_close - 1) * 100


def fee(price, qty, side, day):
    return equity_charges(price, qty, side, day, intraday=True)['total']


def indicators(bars):
    """Session-reset EMA (SMA9 seed), typical-price volume VWAP, HA close."""
    pv = volume = 0
    ema = None
    for index, bar in enumerate(bars):
        pv += (bar['high'] + bar['low'] + bar['close']) / 3 * bar['volume']
        volume += bar['volume']
        if index == 8:
            ema = sum(b['close'] for b in bars[:9]) / 9
        elif index > 8:
            ema += .2 * (bar['close'] - ema)
        bar.update(ema9=ema, vwap=pv / volume if volume else None,
                   ha_close=sum(bar[k] for k in ('open', 'high', 'low', 'close')) / 4)
    return bars


def signal(bar, min_gap_pct=.1):
    return check_signal(bar, min_gap_pct)[0]


def check_signal(bar, min_gap_pct):
    if not bar:
        return None, 'no_closed_candle', {}
    ema, vwap = bar.get('ema9'), bar.get('vwap')
    body = abs(bar['close'] - bar['open'])
    if not bar.get('complete', True):
        return None, 'incomplete_candle', {}
    if ema is None or not vwap:
        return None, 'indicators_unavailable', {}
    if not body:
        return None, 'zero_body', {}
    sign = 1 if ema >= vwap else -1
    side = 'buy' if sign == 1 else 'sell'
    low, high = sorted((bar['open'], bar['close']))
    fraction = max(0, min(body, high - ema if sign == 1 else ema - low)) / body
    spread = sign * (ema - vwap)
    confirmed = sign * (bar['close'] - ema) > 0 or sign * (bar['ha_close'] - ema) > 0
    metrics = dict(side=side, body_fraction=fraction, separation_pct=spread / vwap * 100,
                   close_confirmed=confirmed)
    if spread <= 0 or spread / vwap < min_gap_pct / 100 - 1e-12:
        return None, 'gap_below_minimum', metrics
    if fraction < .6 - 1e-12:
        return None, 'body_below_minimum', metrics
    if not confirmed:
        return None, 'close_unconfirmed', metrics
    setup = dict(side=side, sign=sign, signal_time=bar['timestamp'], ema9=ema, vwap=vwap,
                 body_fraction=fraction, separation_pct=metrics['separation_pct'],
                 reason=f'EMA9/VWAP separation {metrics["separation_pct"]:.3f}%; body {fraction:.1%}; regular or HA close confirmed')
    return setup, 'qualified', metrics


def aggregate(minutes):
    groups = {}
    for bar in minutes:
        groups.setdefault(bar['timestamp'] // INTERVAL * INTERVAL, []).append(bar)
    result = []
    for timestamp, rows in sorted(groups.items()):
        rows = sorted(rows, key=lambda b: b['timestamp'])
        if [b['timestamp'] for b in rows] != [timestamp + n * 60000 for n in range(3)]:
            continue
        result.append(dict(timestamp=timestamp, open=rows[0]['open'], high=max(b['high'] for b in rows),
                           low=min(b['low'] for b in rows), close=rows[-1]['close'],
                           volume=sum(b['volume'] for b in rows), complete=True))
    return indicators(result)


class Engine:
    def __init__(self, config, trades=None):
        self.config = config
        self.trades = deepcopy(trades or [])
        self.stocks = {}
        self.paused = False
        self.decisions = {}
        self.decisions_dirty = False
        self.rejected_quotes = {}
        self.entry_candidates = {}

    def record_decision(self, stock, boundary, now_ms, reason, bar=None, quote=None, trade_id=None, **ranking):
        key = (stock['symbol'], boundary)
        if key in self.decisions:
            return
        threshold = self.config['min_gap_pct']
        _, signal_result, metrics = check_signal(bar, threshold)
        timestamp = quote['trade_timestamp'] if quote else None
        self.decisions[key] = dict(
            symbol=stock['symbol'], entry_boundary=boundary, recorded_at=now_ms,
            reason=reason, signal_result=signal_result, min_gap_pct=threshold,
            history_ready=stock['ready'],
            signal_candle=deepcopy(bar), quote_time=timestamp,
            quote_price=quote['price'] if quote and math.isfinite(quote['price']) else None,
            boundary_delay_ms=timestamp-boundary if timestamp is not None else None,
            quote_age_ms=now_ms-timestamp if timestamp is not None else None,
            trade_id=trade_id, **metrics, **ranking)
        self.decisions_dirty = True
        self.rejected_quotes.pop(key, None)

    def rank_entries(self, now_ms):
        if not self.entry_candidates:
            return
        boundary = next(iter(self.entry_candidates))[1]
        if (now_ms < boundary + ENTRY_WINDOW + MAX_QUOTE_AGE
                and any((stock['symbol'], boundary) not in self.decisions
                        and (stock['symbol'], boundary) not in self.entry_candidates
                        for stock in self.stocks.values())):
            return
        candidates = list(self.entry_candidates.values())
        self.entry_candidates.clear()
        eligible = []
        for candidate in candidates:
            stock, bar, quote = (candidate[key] for key in ('stock', 'bar', 'quote'))
            reason = None
            setup, signal_reason, _ = check_signal(bar, self.config['min_gap_pct'])
            volume = quote.get('volume')
            change = day_change(quote['price'], quote.get('previous_close') or stock.get('previous_close'))
            if not 0 <= now_ms - quote['trade_timestamp'] <= MAX_QUOTE_AGE:
                reason = 'quote_expired_before_ranking'
            elif not setup:
                reason = signal_reason
            elif volume is None or change is None:
                reason = 'ranking_data_unavailable'
            candidate.update(setup=setup, day_volume=volume, day_change_pct=change)
            if reason:
                self.record_ranking(candidate, boundary, now_ms, reason)
            else:
                eligible.append(candidate)
        by_volume = sorted(eligible, key=lambda c: (-c['day_volume'], c['stock']['symbol']))
        for rank, candidate in enumerate(by_volume, 1):
            candidate['volume_rank'] = rank
            if rank > 10:
                self.record_ranking(candidate, boundary, now_ms, 'outside_top_ten_volume')
        by_change = sorted(by_volume[:10], key=lambda c: (-c['day_change_pct'], c['volume_rank']))
        for rank, candidate in enumerate(by_change, 1):
            candidate['day_change_rank'] = rank
            if rank > 5:
                self.record_ranking(candidate, boundary, now_ms, 'outside_top_five_day_change')
        candidates = sorted(by_change[:5], key=lambda c: (-c['setup']['separation_pct'], c['day_change_rank']))
        clock = datetime.fromtimestamp(now_ms / 1000, IST)
        day, hhmm = clock.date().isoformat(), clock.strftime('%H:%M')
        positions = [t for t in self.trades if t['status'] == 'open']
        slots = MAX_POSITIONS - len(positions)
        exposure = sum(t['entry_price'] * t['qty'] for t in positions)
        realized = sum(t['net_pnl'] for t in self.trades if t['status'] == 'closed' and t['day'] == day)
        cash = PAPER_CAPITAL + realized - exposure / LEVERAGE - sum(t['entry_charges'] for t in positions)
        for rank, candidate in enumerate(candidates, 1):
            stock, bar, quote, setup = (candidate[key] for key in ('stock', 'bar', 'quote', 'setup'))
            price = quote['price']
            trade_id = None
            budget = None
            if self.paused:
                reason = 'entries_paused'
            elif hhmm >= min(self.config['entry_cutoff'], SQUARE_OFF):
                reason = 'entry_cutoff'
            elif slots <= 0:
                reason = 'slots_full'
            elif not 0 <= now_ms - quote['trade_timestamp'] <= MAX_QUOTE_AGE:
                reason = 'quote_expired_before_ranking'
            else:
                setup, reason, _ = check_signal(bar, self.config['min_gap_pct'])
                if setup:
                    cash_per_slot = max(0, cash / slots)
                    budget = max(0, min((PAPER_CAPITAL * LEVERAGE - exposure) / slots,
                                        cash_per_slot * LEVERAGE))
                    qty = int(budget / price)
                    while qty and qty * price / LEVERAGE + fee(price, qty, setup['side'], day) > cash_per_slot:
                        qty -= 1
                    if qty:
                        trade_id, entry_fee = self.open_trade(stock, bar, quote, now_ms, day, setup, qty, rank, budget)
                        reason = 'entered'
                        slots -= 1
                        exposure += qty * price
                        cash -= qty * price / LEVERAGE + entry_fee
                    else:
                        reason = 'insufficient_capital'
            self.record_ranking(candidate, boundary, now_ms, reason, trade_id, rank, budget)

    def record_ranking(self, candidate, boundary, now_ms, reason, trade_id=None, rank=None, budget=None):
        self.record_decision(candidate['stock'], boundary, candidate['first_seen'], reason,
                             candidate['bar'], candidate['first_quote'], trade_id,
                             gap_rank=rank, slot_budget=budget, ranked_at=now_ms,
                             ranked_quote_time=candidate['quote']['trade_timestamp'],
                             day_volume=candidate['day_volume'], day_change_pct=candidate['day_change_pct'],
                             volume_rank=candidate.get('volume_rank'), day_change_rank=candidate.get('day_change_rank'))

    def discard_candidates(self):
        for (_, boundary), candidate in self.entry_candidates.items():
            self.record_decision(candidate['stock'], boundary, candidate['first_seen'], 'feed_interrupted',
                                 candidate['bar'], candidate['first_quote'])
        self.entry_candidates.clear()

    def open_trade(self, stock, bar, quote, now_ms, day, setup, qty, rank, budget):
        price, timestamp = quote['price'], quote['trade_timestamp']
        entry_fee = fee(price, qty, setup['side'], day)
        trade_id = uuid4().hex
        target_pct = self.config['target_pct']
        self.trades.append(dict(id=trade_id, symbol=stock['symbol'], name=stock.get('name', stock['symbol']),
                                day=day, status='open', **setup, entry_price=price, qty=qty,
                                entry_time=now_ms, entry_quote_time=timestamp, entry_charges=entry_fee, charges=entry_fee,
                                target=price * (1 + setup['sign'] * target_pct / 100), target_pct=target_pct,
                                min_gap_pct=self.config['min_gap_pct'], mark_price=price, mark_time=timestamp,
                                unrealized_pnl=0, exit_price=None, exit_time=None, exit_reason=None,
                                gross_pnl=None, net_pnl=None, signal_candle=deepcopy(bar), gap_rank=rank,
                                slot_budget=budget, leverage=LEVERAGE))
        return trade_id, entry_fee

    def expire_entry_window(self, boundary, now_ms):
        for stock in self.stocks.values():
            key = (stock['symbol'], boundary)
            if key in self.decisions:
                continue
            bar = next((b for b in reversed(stock['bars']) if b['timestamp'] == boundary-INTERVAL), None)
            rejected = self.rejected_quotes.get(key)
            if rejected:
                quote, observed_at, reason = rejected
                self.record_decision(stock, boundary, observed_at, reason, bar, quote)
            else:
                self.record_decision(stock, boundary, now_ms, 'no_fresh_tick', bar)

    def apply_config(self, config):
        self.config = config
        for trade in self.trades:
            if trade['status'] == 'open':
                trade['target_pct'] = config['target_pct']
                trade['target'] = trade['entry_price'] * (1 + trade['sign'] * config['target_pct'] / 100)

    def seed(self, item, minutes, clock):
        bars = aggregate(minutes)
        start = int(clock.replace(hour=9, minute=15, second=0, microsecond=0).timestamp() * 1000)
        boundary = int(clock.timestamp() * 1000) // INTERVAL * INTERVAL
        complete = [b['timestamp'] for b in bars] == list(range(start, boundary, INTERVAL))
        self.stocks[item['key']] = dict(**item, bars=bars, current=None, last_tick=0, volume=None,
                                       ready=complete, message='Warming up' if complete else 'History gap: entries blocked')

    def position(self, symbol):
        return next((t for t in self.trades if t['symbol'] == symbol and t['status'] == 'open'), None)

    def close(self, trade, price, timestamp, reason):
        day = datetime.fromtimestamp(timestamp / 1000, IST).date().isoformat()
        charges = trade['entry_charges'] + fee(price, trade['qty'], 'sell' if trade['side'] == 'buy' else 'buy', day)
        gross = trade['sign'] * (price - trade['entry_price']) * trade['qty']
        trade.update(status='closed', exit_price=price, exit_time=timestamp, exit_reason=reason,
                     charges=charges, gross_pnl=gross, net_pnl=gross - charges)
        stock = next((s for s in self.stocks.values() if s['symbol'] == trade['symbol']), None)
        if stock:
            trade['chart_bars'] = deepcopy(stock['bars'] + ([stock['current']] if stock['current'] else []))

    def square_off(self, now_ms, *, overdue=False):
        """At the deadline, use the last observed paper mark and retain its timestamp."""
        reason = ('Overdue session square-off at last observed price' if overdue
                  else '14:45 IST square-off at last observed price')
        for trade in self.trades:
            if trade['status'] == 'open':
                trade['exit_quote_time'] = trade.get('mark_time', trade['entry_time'])
                self.close(trade, trade.get('mark_price', trade['entry_price']), now_ms, reason)

    def finish_session(self, boundary):
        for stock in self.stocks.values():
            current = stock['current']
            if current and current['timestamp']+INTERVAL == boundary:
                stock['bars'].append(current)
                stock['current'] = None
                indicators(stock['bars'])

    def tick(self, quote, now_ms):
        stock = self.stocks.get(quote['key'])
        timestamp, price = quote['trade_timestamp'], quote['price']
        if not stock:
            return
        boundary = timestamp // INTERVAL * INTERVAL
        invalid_price = not math.isfinite(price) or price <= 0
        if invalid_price or not 0 <= now_ms - timestamp <= MAX_QUOTE_AGE:
            if 0 <= now_ms - boundary <= ENTRY_WINDOW + MAX_QUOTE_AGE and timestamp - boundary <= ENTRY_WINDOW:
                key = (stock['symbol'], boundary)
                if key not in self.decisions:
                    reason = 'invalid_price' if invalid_price else ('future_tick' if timestamp > now_ms else 'stale_tick')
                    self.rejected_quotes.setdefault(key, (quote, now_ms, reason))
            return
        if timestamp <= stock['last_tick']:
            return
        clock = datetime.fromtimestamp(timestamp / 1000, IST)
        hhmm, day = clock.strftime('%H:%M'), clock.date().isoformat()
        if not CHART_START <= hhmm < SESSION_END:
            return
        stock['last_tick'] = timestamp
        stock['price'] = price
        current, closed = stock['current'], None
        first_tick = current is None or current['timestamp'] != boundary
        volume = quote.get('volume')
        delta = max(0, volume - stock['volume']) if volume is not None and stock['volume'] is not None else 0
        stock['volume'] = volume
        if current and current['timestamp'] != boundary:
            current['complete'] = current['complete'] and boundary == current['timestamp'] + INTERVAL
            stock['bars'].append(current)
            indicators(stock['bars'])
            closed = current
            if not current['complete']:
                stock['ready'] = False
            current = None
        if current is None:
            # A late subscription cannot claim to know the candle open or its volume.
            current = dict(timestamp=boundary, open=price, high=price, low=price, close=price,
                           volume=delta, first_tick=timestamp,
                           complete=timestamp - boundary <= ENTRY_WINDOW and volume is not None)
            stock['current'] = current
        else:
            current.update(high=max(current['high'], price), low=min(current['low'], price), close=price,
                           volume=current['volume'] + delta)
        candidate_key = (stock['symbol'], boundary)
        if candidate_key in self.entry_candidates:
            self.entry_candidates[candidate_key]['quote'] = quote
        trade = self.position(stock['symbol'])
        if trade:
            if first_tick:
                self.record_decision(stock, boundary, now_ms, 'position_open', closed, quote)
            trade.update(mark_price=price, mark_time=timestamp,
                         unrealized_pnl=trade['sign'] * (price - trade['entry_price']) * trade['qty'])
            stop_bar = closed
            stop_pct = self.config['stop_spread_pct']
            spread_pct = None
            if (stop_bar and stop_bar.get('complete') and stock['ready']
                    and stop_bar.get('ema9') is not None and stop_bar.get('vwap')):
                spread_pct = trade['sign'] * (stop_bar['ema9'] - stop_bar['vwap']) / stop_bar['vwap'] * 100
            if day != trade['day'] or hhmm >= self.config['square_off']:
                self.close(trade, price, timestamp, 'Session square-off / recovered exposure')
            elif trade['sign'] * (price - trade['target']) >= 0:
                target_pct = trade.get('target_pct', .5)
                self.close(trade, price, timestamp, f'{target_pct:g}% profit target')
            elif spread_pct is not None and spread_pct <= -stop_pct + 1e-12:
                trade.update(exit_spread_pct=spread_pct, stop_spread_pct=stop_pct)
                self.close(trade, price, timestamp, f'EMA9/VWAP spread reached {spread_pct:.3f}% (stop {stop_pct:g}%)')
            return  # Never exit and reverse on the same tick.
        if not first_tick or candidate_key in self.decisions:
            return
        observed_time = datetime.fromtimestamp(now_ms / 1000, IST).strftime('%H:%M')
        blocked = next((reason for condition, reason in (
            (self.paused, 'entries_paused'), (hhmm < ENTRY_START, 'before_entry_start'),
            (max(hhmm, observed_time) >= min(self.config['entry_cutoff'], SQUARE_OFF), 'entry_cutoff'),
            (timestamp - boundary > ENTRY_WINDOW, 'late_first_tick'),
            (closed is None, 'no_closed_candle'), (not stock['ready'], 'history_gap'),
        ) if condition), None)
        if blocked:
            self.record_decision(stock, boundary, now_ms, blocked, closed, quote)
            return
        setup, reason, _ = check_signal(closed, self.config['min_gap_pct'])
        if not setup:
            self.record_decision(stock, boundary, now_ms, reason, closed, quote)
            return
        self.entry_candidates[candidate_key] = dict(stock=stock, bar=deepcopy(closed), setup=setup,
                                                     quote=quote, first_quote=quote, first_seen=now_ms)

    def snapshot(self):
        stocks = []
        for stock in self.stocks.values():
            bars = deepcopy(stock['bars'])
            if stock['current']:
                bars.append(deepcopy(stock['current']))
            for bar in bars:
                bar['day_change_pct'] = day_change(bar['close'], stock.get('previous_close'))
            stocks.append({k: deepcopy(v) for k, v in stock.items() if k not in ('bars', 'current', 'volume')} | {'bars': bars})
        return dict(stocks=stocks, trades=deepcopy(self.trades), paused=self.paused)
