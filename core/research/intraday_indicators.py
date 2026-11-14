"""Fixed HDFCBANK RSI/SMA/Parabolic SAR experiment on audited minute bars."""
from collections import deque
from datetime import datetime, timedelta
import hashlib
import json
import math

from core.execution.zerodha import equity_charges, SOURCES
from core.research import intraday_data

ISIN = 'INE040A01034'
REPORT_ID = 'hdfcbank-rsi-ma-sar'


def indicator_series(bars, *, rsi_period=14, sar_start=.02, sar_increment=.02, sar_max=.20):
    """Wilder RSI, close SMA20 and Parabolic SAR with causal continuous state.

    SAR seeds on bar two from the first close comparison and first high/low.
    Apply recurrence, reversal, then prior-two-bar range constraint (TradingView).
    """
    result, window = [], deque(maxlen=20)
    gains, losses, gain, loss = [], [], None, None
    sar = ep = up = None
    af = sar_start
    for i, b in enumerate(bars):
        window.append(b['close'])
        if i:
            change = b['close']-bars[i-1]['close']
            g, l = max(change, 0), max(-change, 0)
            if i <= rsi_period:
                gains.append(g)
                losses.append(l)
                if i == rsi_period:
                    gain, loss = sum(gains)/rsi_period, sum(losses)/rsi_period
            else:
                gain = (gain*(rsi_period-1)+g)/rsi_period
                loss = (loss*(rsi_period-1)+l)/rsi_period
            first = i == 1
            if first:
                up = b['close'] > bars[0]['close']
                sar = bars[0]['low'] if up else bars[0]['high']
                ep = b['high'] if up else b['low']
            sar += af*(ep-sar)
            reversal = (up and sar > b['low']) or (not up and sar < b['high'])
            if reversal:
                sar = max(ep, b['high']) if up else min(ep, b['low'])
                up = not up
                ep = b['high'] if up else b['low']
                af = sar_start
            elif not first:
                if (up and b['high'] > ep) or (not up and b['low'] < ep):
                    ep = b['high'] if up else b['low']
                    af = min(sar_max, af+sar_increment)
            previous = bars[max(0, i-2):i]
            sar = min(sar, *(p['low'] for p in previous)) if up else max(sar, *(p['high'] for p in previous))
        rsi = None if gain is None else (50. if gain == loss == 0 else 100. if loss == 0 else 100-100/(1+gain/loss))
        result.append(dict(rsi=rsi, ma=sum(window)/20 if len(window)==20 else None, sar=sar))
    return result


def signal(bar, values):
    if any(values[k] is None for k in ('rsi', 'ma', 'sar')):
        return None
    prices = [bar[k] for k in ('open', 'high', 'low', 'close')]
    if bar['close'] > bar['open'] and min(prices) > max(values['ma'], values['sar']) and values['rsi'] > 50:
        return 'long'
    if bar['close'] < bar['open'] and max(prices) < min(values['ma'], values['sar']) and values['rsi'] < 50:
        return 'short'
    return None


def fees_for(entry, exit_price, quantity, direction, day):
    buy = equity_charges(exit_price if direction=='short' else entry, quantity, 'buy', day, intraday=True)
    sell = equity_charges(entry if direction=='short' else exit_price, quantity, 'sell', day, intraday=True)
    return {k:buy[k]+sell[k] for k in buy if k!='total'}


def position_size(capital, entry, stop, target, direction, day):
    """Reserve both legs' estimated fees at the larger of stop/target turnover."""
    lo, hi = 0, max(0, math.floor(capital*5/entry))
    while lo < hi:
        mid = (lo+hi+1)//2
        reserve = sum(fees_for(entry, max(stop, target), mid, direction, day).values())
        if mid*entry/5+reserve <= capital:
            lo = mid
        else:
            hi = mid-1
    return lo


def exit_trade(bars, signal_index, target, stop, direction):
    """Ignore the next candle; the hard 15:15 open exit always remains active."""
    short = direction == 'short'
    for j in range(signal_index+1, len(bars)):
        b = bars[j]
        if b['time'] == '15:15':
            return b['open'], j, 'Session exit', False
        if j == signal_index+1:
            continue
        stop_gap = b['open'] >= stop if short else b['open'] <= stop
        if stop_gap:
            return b['open'], j, 'Stop loss (gap)', False
        target_hit = b['low'] <= target <= b['high']
        stop_hit = b['low'] <= stop <= b['high']
        if stop_hit:
            return stop, j, 'Stop loss', target_hit
        # A favorable opening gap fills at the target, without price improvement.
        if target_hit or (b['open'] <= target if short else b['open'] >= target):
            return target, j, 'Target reached', False
    raise ValueError('Missing mandatory 15:15 exit candle.')


def simulate(sessions, expected, warmup_day, *, capital=500000, entry_after='09:45'):
    from scripts.backfill_nifty50_stock_minutes import stock_audit
    from core.research.intraday_target import validate_entry_time
    validate_entry_time(entry_after)
    if not expected or expected != sorted(set(expected)) or warmup_day >= expected[0]:
        raise ValueError('Need ordered unique sessions and a prior warmup day.')
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError('Starting capital must be positive.')
    ordered, by_day, digest = [], {}, hashlib.sha256()
    for day in [warmup_day, *expected]:
        record = sessions.get(day)
        if not record or record.get('instrument', {}).get('isin') != ISIN:
            raise ValueError(f'Missing or wrong instrument: {day}')
        bars = intraday_data.cached_bars(record, day, 1)
        audit = stock_audit(day, bars, ISIN)
        if any(audit[k] for k in ('missing_minutes', 'extra_minutes', 'duplicate_minutes')):
            raise ValueError(f'Incomplete session: {day}')
        digest.update(json.dumps([day,bars],sort_keys=True,separators=(',', ':')).encode())
        by_day[day] = (len(ordered), bars)
        ordered.extend(bars)
    indicators = indicator_series(ordered)
    initial, days, skipped = capital, [], []
    curve = [dict(date=expected[0]+' · initial', equity=capital)]
    for day in expected:
        offset, bars = by_day[day]
        trade, reason = None, 'No qualifying signal'
        if bars[0]['time'] != '09:15' or not any(b['time']=='15:15' for b in bars):
            reason = 'Special session without regular entry/exit times'
        else:
            for i, b in enumerate(bars):
                entry_dt = datetime.fromisoformat(day+'T'+b['time'])+timedelta(minutes=1)
                if entry_dt.strftime('%H:%M') >= '15:15':
                    break
                # Gate only new entries; indicators above include every candle.
                if entry_dt.strftime('%H:%M') <= entry_after:
                    continue
                values = indicators[offset+i]
                direction = signal(b, values)
                if not direction:
                    continue
                entry = b['close']
                target = entry*(.997 if direction=='short' else 1.003)
                stop = b['high'] if direction=='short' else b['low']
                quantity = position_size(capital, entry, stop, target, direction, day)
                if not quantity:
                    reason = 'Insufficient capital including charges'
                    break
                exit_price, j, exit_reason, ambiguous = exit_trade(bars, i, target, stop, direction)
                fees = fees_for(entry, exit_price, quantity, direction, day)
                charges = sum(fees.values())
                gross = (entry-exit_price if direction=='short' else exit_price-entry)*quantity
                trade = dict(date=day, direction=direction, signal_time=b['time'],
                    entry_time=entry_dt.strftime('%H:%M'), entry_timestamp=entry_dt.isoformat()+'+05:30',
                    entry_price=entry, signal_open=b['open'], signal_high=b['high'],
                    signal_low=b['low'], signal_close=b['close'], **values,
                    target_price=target, stop_price=stop, quantity=quantity,
                    skipped_candle_time=bars[i+1]['time'],
                    monitoring_from=bars[i+2]['time'], exit_price=exit_price,
                    exit_time=bars[j]['time'], exit_reason=exit_reason, ambiguous_exit=ambiguous,
                    entry_side='sell' if direction=='short' else 'buy',
                    exit_side='buy' if direction=='short' else 'sell',
                    outcome='success' if exit_reason=='Target reached' else 'failure',
                    fees=fees, charges=charges, brokerage=fees['brokerage'],
                    other_charges=charges-fees['brokerage'], gross_pnl=gross, net_pnl=gross-charges,
                    opening_capital=capital, closing_capital=capital+gross-charges)
                capital = trade['closing_capital']
                days.append(trade)
                break
        if trade is None:
            skipped.append(dict(date=day, reason=reason))
        curve.append(dict(date=day, equity=capital))
    peak, drawdown = initial, 0
    for point in curve:
        peak = max(peak, point['equity'])
        drawdown = max(drawdown, (peak-point['equity'])/peak*100)
    gross, charges = sum(t['gross_pnl'] for t in days), sum(t['charges'] for t in days)
    wins = sum(t['net_pnl'] for t in days if t['net_pnl'] > 0)
    losses = -sum(t['net_pnl'] for t in days if t['net_pnl'] < 0)
    return dict(id=REPORT_ID, strategy_type='rsi_ma_sar', stock='HDFCBANK', stock_name='HDFC Bank Ltd.',
        isin=ISIN, direction='both', strategy=f'RSI 14 / SMA 20 / SAR · entries after {entry_after} · 0.3% target · signal-candle stop',
        entry_after=entry_after,
        start=expected[0], end=expected[-1], warmup_day=warmup_day, starting_capital=initial,
        leverage=5, target_pct=.3, stop_loss_enabled=True, outcome_basis='target_reached',
        trade_count=len(days), trading_days=len(days), expected_sessions=len(expected),
        success_days=sum(t['outcome']=='success' for t in days),
        failure_days=sum(t['outcome']=='failure' for t in days),
        net_profitable_days=sum(t['net_pnl']>0 for t in days),
        stop_loss_exits=sum(t['exit_reason'].startswith('Stop loss') for t in days),
        ambiguous_days=sum(t['ambiguous_exit'] for t in days),
        total_gross_pnl=gross, total_charges=charges, total_brokerage=sum(t['brokerage'] for t in days),
        final_pnl=gross-charges, final_capital=capital, return_pct=(capital/initial-1)*100,
        max_drawdown_pct=drawdown, profit_factor=wins/losses if losses else None,
        expectancy_rupees=(gross-charges)/len(days) if days else 0,
        days=days, skipped=skipped, curve=curve, input_sha256=digest.hexdigest(), fee_sources=SOURCES,
        assumptions=[
            'First qualifying completed one-minute candle each day, either direction; at most one trade. No re-entry.',
            f'Entry time must be strictly after {entry_after} IST. Indicators continue through earlier candles; earlier signals are not queued. For 09:45, the earliest qualifying signal candle starts at 09:45 and closes for entry at 09:46.',
            'Green: all OHLC strictly above SMA20 and SAR, RSI14 >50. Red: all strictly below both, RSI14 <50. Doji/equality does not qualify.',
            'Wilder RSI14 on closes (flat RSI=50); SMA20 on closes; Parabolic SAR start/increment .02, maximum .20. All include the signal candle.',
            'Initialize on the full previous trading day; carry continuous state across all subsequent sessions. Continue indicators on skipped candles and after exits.',
            'Minute timestamps label candle starts. Entry uses signal close at start+1 minute. This is an idealized close fill with zero slippage, spread, tick rounding or market impact.',
            'Ignore the entire candle immediately after the signal for target/stop exits; monitor from the following candle. The mandatory 15:15 open exit overrides this skip.',
            'Target 0.3% from entry; fixed stop at signal low for long or signal high for short. Short exits always BUY to cover.',
            'Adverse stop gaps fill at monitored candle open; otherwise stop wins when both levels are inside a candle. Favorable target gaps fill at target, without price improvement. Skipped-candle price movements do not trigger exits retroactively.',
            'Force exit at 15:15 open; never inspect that candle high/low. No entries at or after 15:15, no overnight positions; irregular sessions without the cutoff are excluded.',
            'Whole shares use 5x current net equity, reserving both legs estimated charges at larger stop/target turnover. Fees compound daily. Actual margin availability and forced margin liquidation are not modeled.',
            'Zerodha trade-date intraday brokerage, STT, exchange, IPFT, SEBI, stamp and GST. Excludes contract-note rounding, auto-square-off fees, AMC and income tax.',
            'Success means target reached; net-profitable count is separate. Maximum drawdown uses daily closing equity. Missing/incomplete data fails validation; prices are never fabricated.'
        ])
