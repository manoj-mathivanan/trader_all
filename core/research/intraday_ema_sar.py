"""Replay the EMA/SAR gap and candle-colour strategy on verified minute bars."""
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
import math

from core.research.intraday_indicators import fees_for, indicator_series
from core.research.intraday_data import IST

REPORT_ID = 'ema-sar-rsi-intraday'
RSI_OVERRIDE_FIELDS = ('long_entry_rsi', 'long_exit_rsi', 'short_entry_rsi', 'short_exit_rsi')


@dataclass(frozen=True)
class Config:
    interval_minutes: int = 2
    capital: float = 500000
    leverage: float = 1
    gap_pct: float = .2
    exit_gap_pct: float | None = None
    ema_period: int = 20
    rsi_period: int = 14
    rsi_level: float = 50
    long_entry_rsi: float | None = None
    long_exit_rsi: float | None = None
    short_entry_rsi: float | None = None
    short_exit_rsi: float | None = None
    rsi_filter: bool = True
    colour_filter: bool = True
    sar_start: float = .02
    sar_increment: float = .02
    sar_max: float = .20
    entry_after: str = '09:30'
    entry_before: str | None = None
    exit_time: str = '15:15'
    min_entry_body_pct: float = 0.

    def __post_init__(self):
        if not 1 <= self.interval_minutes <= 60 or min(self.ema_period, self.rsi_period) < 2:
            raise ValueError('Use a 1–60 minute interval and EMA/RSI periods of at least 2.')
        numbers = (self.capital, self.leverage, self.gap_pct, self.rsi_level,
                   self.sar_start, self.sar_increment, self.sar_max)
        if not all(map(math.isfinite, numbers)) or not math.isfinite(self.capital * self.leverage):
            raise ValueError('Strategy numbers must be finite.')
        if self.capital <= 0 or self.leverage < 1 or self.gap_pct < 0 or not 0 <= self.rsi_level <= 100:
            raise ValueError('Invalid capital, leverage, gap or RSI level.')
        if any(not 0 <= level <= 100 for level in (*self.rsi_thresholds(), *self.rsi_thresholds(holding=True))):
            raise ValueError('RSI thresholds must be between 0 and 100.')
        if self.exit_gap_pct is not None and not 0 <= self.exit_gap_pct <= self.gap_pct:
            raise ValueError('The exit gap must be between zero and the entry gap.')
        if not math.isfinite(self.min_entry_body_pct) or self.min_entry_body_pct < 0:
            raise ValueError('The minimum entry candle body percent must be finite and nonnegative.')
        if not (0 < self.sar_start <= self.sar_max <= 1 and 0 < self.sar_increment <= self.sar_max):
            raise ValueError('Invalid Parabolic SAR acceleration factors.')
        entry_before = self.exit_time if self.entry_before is None else self.entry_before
        for clock in (self.entry_after, entry_before, self.exit_time):
            if datetime.strptime(clock, '%H:%M').strftime('%H:%M') != clock:
                raise ValueError('Use HH:MM for IST times.')
        if not '09:15' <= self.entry_after < entry_before <= self.exit_time <= '15:29':
            raise ValueError('Use an ordered entry window ending by the session exit within 09:15–15:29 IST.')

    def rsi_thresholds(self, *, holding=False):
        levels = (self.long_exit_rsi, self.short_exit_rsi) if holding else (self.long_entry_rsi, self.short_entry_rsi)
        return tuple(self.rsi_level if level is None else level for level in levels)


def aggregate(minutes, interval):
    # Each uninterrupted segment gets its own anchor. Drop the incomplete tail.
    for _, segment in groupby(enumerate(minutes), key=lambda pair: pair[1]['timestamp'] - pair[0]*60000):
        bars = [bar for _, bar in segment]
        for i in range(0, len(bars) - interval + 1, interval):
            chunk = bars[i:i+interval]
            first, last = chunk[0], chunk[-1]
            close_time = datetime.fromtimestamp(last['timestamp']/1000 + 60, IST).strftime('%H:%M')
            yield dict(time=first['time'], close_time=close_time, open=first['open'],
                       high=max(b['high'] for b in chunk), low=min(b['low'] for b in chunk),
                       close=last['close'])


def setup(bar, ema, rsi, sar, config, *, holding=False):
    if ema is None or sar is None or (config.rsi_filter and rsi is None):
        return None, None
    gap_pct = config.exit_gap_pct if holding and config.exit_gap_pct is not None else config.gap_pct
    threshold = gap_pct / 100
    long_rsi, short_rsi = config.rsi_thresholds(holding=holding)
    if (sar < ema * (1-threshold) and (not config.colour_filter or bar['close'] > bar['open'])
            and (not config.rsi_filter or rsi > long_rsi)):
        return 'long', (ema-sar) / ema * 100
    if (sar > ema * (1+threshold) and (not config.colour_filter or bar['close'] < bar['open'])
            and (not config.rsi_filter or rsi < short_rsi)):
        return 'short', (sar-ema) / ema * 100
    return None, None


def entry_reserve(price, quantity, side, day, leverage):
    charges = sum(fees_for(price, price, quantity, side, day).values())
    return quantity * price / leverage + charges


def stop_risk(price, stop_price, quantity, side, day):
    return quantity * abs(price - stop_price) + sum(fees_for(price, stop_price, quantity, side, day).values())


def shares(equity, price, side, day, leverage, *, risk_budget=None, stop_price=None):
    """Size whole shares within the cash reserve and optional cost of a stop fill."""
    lo, hi = 0, max(0, math.floor(equity * leverage / price))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if (entry_reserve(price, mid, side, day, leverage) <= equity
                and (risk_budget is None or stop_risk(price, stop_price, mid, side, day) <= risk_budget)):
            lo = mid
        else:
            hi = mid - 1
    return lo


def indicator_context(sessions, test_days, config):
    ordered, offsets = [], {}
    for day, minutes in sorted(sessions.items()):
        bars = list(aggregate(minutes, config.interval_minutes))
        offsets[day] = len(ordered), bars
        ordered.extend(bars)
    warmup_bars = max(config.ema_period, config.rsi_period + 1) if config.rsi_filter else config.ema_period
    if offsets[test_days[0]][0] < warmup_bars:
        raise ValueError('Insufficient complete candles before the test window to warm up indicators.')
    values = indicator_series(ordered, rsi_period=config.rsi_period, sar_start=config.sar_start,
                              sar_increment=config.sar_increment, sar_max=config.sar_max)
    period = config.ema_period
    ema = sum(bar['close'] for bar in ordered[:period]) / period
    values[period-1]['ema'] = ema
    for i in range(period, len(ordered)):
        ema += 2/(period+1) * (ordered[i]['close'] - ema)
        values[i]['ema'] = ema
    return offsets, values


def signal_events(bars, values, offset, config, factor):
    distinct_exit = (config.exit_gap_pct is not None
                     or config.rsi_thresholds() != config.rsi_thresholds(holding=True))
    for i, (bar, following) in enumerate(zip(bars, bars[1:])):
        time = following['time']
        if time >= config.exit_time:
            break
        if bar['close_time'] == time:
            v = values[offset+i]
            side, gap = setup(bar, v.get('ema'), v['rsi'], v['sar'], config)
            holding_side = side
            if distinct_exit:
                holding_side, _ = setup(bar, v.get('ema'), v['rsi'], v['sar'], config, holding=True)
            if side and config.min_entry_body_pct:
                opening = bar['open']
                minimum_body = opening * (config.min_entry_body_pct / 100)
                if opening - minimum_body < bar['close'] < opening + minimum_body:
                    side, gap = None, None
            yield time, following['open'] * factor, side, gap, holding_side, v


def entry_fields(day, side, time, price, indicators, gap, *, quantity=None):
    entry = dict(date=day, direction=side, entry_time=time, entry_price=price)
    if quantity is not None:
        entry['quantity'] = quantity
    return dict(entry, rsi=indicators['rsi'], ema=indicators['ema'], sar=indicators['sar'], gap_pct=gap)


def settle_trade(plan, quantity, equity):
    entry, price, side, day = (plan[k] for k in ('entry_price', 'exit_price', 'direction', 'date'))
    charges = sum(fees_for(entry, price, quantity, side, day).values())
    gross = (price-entry if side == 'long' else entry-price) * quantity
    net = gross - charges
    return dict(plan, quantity=quantity, gross_pnl=gross, charges=charges, net_pnl=net,
                closing_capital=equity+net)


def apply_stop_loss(plan, minutes, factor, percentage):
    """Check one-minute opening gaps and adverse extremes before the scheduled exit."""
    short = plan['direction'] == 'short'
    stop = plan['entry_price'] * (1 + (1 if short else -1)*percentage/100)
    planned = dict(plan, stop_price=stop, exit_at_open=True)
    for bar in minutes:
        time = bar['time']
        if time >= plan['exit_time']:
            break
        if time < plan['entry_time']:
            continue
        opening = bar['open'] * factor
        opening_hit = opening >= stop if short else opening <= stop
        adverse = bar['high' if short else 'low'] * factor
        touched = adverse >= stop if short else adverse <= stop
        if opening_hit or touched:
            return dict(planned, exit_time=time, exit_price=opening if opening_hit else stop,
                        exit_at_open=opening_hit,
                        exit_reason='Stop loss gap' if opening_hit and opening != stop else 'Stop loss')
    return planned


def planned_trades(sessions, test_days, config, *, fill_factor=lambda day: 1, stop_loss_pct=None):
    """Price each eligible entry and its rule-based exit before allocating shares."""
    offsets, values = indicator_context(sessions, test_days, config)
    entry_before = config.entry_before or config.exit_time
    for day in test_days:
        cutoff = next((bar for bar in sessions[day] if bar['time'] == config.exit_time), None)
        if cutoff is None:
            continue
        offset, bars = offsets[day]
        factor = fill_factor(day)
        session_exit = dict(exit_time=config.exit_time, exit_price=cutoff['open']*factor, exit_reason='Session exit')
        next_exit = dict(long=session_exit, short=session_exit)
        # Each plan uses the first exit strictly after its fill. The reverse
        # scan determines exits only, and the allocation uses entry-time data.
        events = list(signal_events(bars, values, offset, config, factor))
        for time, price, side, gap, holding_side, v in reversed(events):
            if side and config.entry_after < time < entry_before:
                plan = entry_fields(day, side, time, price, v, gap) | next_exit[side]
                if stop_loss_pct is not None:
                    plan = apply_stop_loss(plan, sessions[day], factor, stop_loss_pct)
                yield plan
            for direction in ('long', 'short'):
                if holding_side != direction:
                    next_exit[direction] = dict(exit_time=time, exit_price=price, exit_reason='Conditions failed')


def simulate(sessions, test_days, config, *, fill_factor=lambda day: 1):
    """Use previous completed candles for orders and keep one position at a time."""
    offsets, values = indicator_context(sessions, test_days, config)

    equity = peak = config.capital
    entry_before = config.entry_before or config.exit_time
    drawdown, trades, skipped = 0., [], []
    curve = [dict(date=test_days[0] + ' · initial', equity=equity)]

    def close_position(position, price, time, reason):
        nonlocal equity, peak, drawdown
        plan = dict(position, exit_time=time, exit_price=price, exit_reason=reason)
        trade = settle_trade(plan, position['quantity'], equity)
        equity = trade['closing_capital']
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak-equity) / peak * 100)
        trades.append(trade)

    for day in test_days:
        offset, bars = offsets[day]
        cutoff = next((bar for bar in sessions[day] if bar['time'] == config.exit_time), None)
        position = None
        first_trade = len(trades)
        factor = fill_factor(day)
        reason = 'No filled setup'
        if cutoff is None:
            reason = 'Session does not include the configured exit minute'
        else:
            for fill_time, price, side, gap, holding_side, v in signal_events(bars, values, offset, config, factor):
                if position and holding_side != position['direction']:
                    close_position(position, price, fill_time, 'Conditions failed')
                    position = None
                if position is None and side and config.entry_after < fill_time < entry_before:
                    qty = shares(equity, price, side, day, config.leverage)
                    if qty:
                        position = entry_fields(day, side, fill_time, price, v, gap, quantity=qty)
                    else:
                        reason = 'Insufficient equity to buy or short one share including charges'
            if position:
                close_position(position, cutoff['open'] * factor, config.exit_time, 'Session exit')
        if len(trades) == first_trade:
            skipped.append(dict(date=day, reason=reason))
        curve.append(dict(date=day, equity=equity))
    return trades, skipped, curve, drawdown
