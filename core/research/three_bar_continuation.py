"""Frozen-rule, completed-candle three-bar momentum continuation experiment."""
import hashlib
import json
import math

from core.execution.zerodha import equity_charges, SOURCES
from core.research import intraday_data, store
from core.research.inside_bar import summary
from core.research.intraday_target import trade_exit

ISIN = 'INE040A01034'


def pattern(a, b, c):
    """Strong impulse, small opposite pause in its leading half, strong breakout."""
    body = a['close'] - a['open']
    sign = 1 if body > 0 else -1
    span = a['high'] - a['low']
    third_span = c['high'] - c['low']
    if span <= 0 or third_span <= 0 or abs(body) < .6 * span:
        return None
    pause = sign * (b['close'] - b['open'])
    if not -abs(body) * .5 <= pause < 0:
        return None
    midpoint = (a['high'] + a['low']) / 2
    if not a['low'] <= b['low'] <= b['high'] <= a['high']:
        return None
    if (b['low'] < midpoint if sign == 1 else b['high'] > midpoint):
        return None
    if sign * (c['close'] - c['open']) < .6 * third_span:
        return None
    if not (c['close'] > a['high'] if sign == 1 else c['close'] < a['low']):
        return None
    return 'long' if sign == 1 else 'short'


def first_signal(bars):
    for i in range(3, len(bars)):
        if bars[i]['time'] >= '15:15':
            break
        direction = pattern(*bars[i-3:i])
        if direction:
            return dict(index=i, direction=direction, pattern_bars=bars[i-3:i])
    return None


def validate_stop_delay(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 359:
        raise ValueError('Stop delay must be a whole number from 0 to 359 minutes')


def execute(bars, event, capital, leverage, execution_bps, *, target_pct=.2, stop_pct=None,
            stop_delay_minutes=0):
    validate_stop_delay(stop_delay_minutes)
    i, short = event['index'], event['direction'] == 'short'
    sign = -1 if short else 1
    slip = execution_bps / 10000
    entry = bars[i]['open'] * (1 + sign * slip)
    quantity = int(capital * leverage // entry)
    if quantity < 1:
        return None
    target = entry * (1 + sign * target_pct / 100)
    stop = entry * (1 - sign * stop_pct / 100) if stop_pct is not None else None
    hour, minute = map(int, bars[i]['time'].split(':'))
    activation = hour * 60 + minute + stop_delay_minutes
    active_from = f'{activation//60:02d}:{activation%60:02d}' if stop is not None else None
    raw_exit, exit_time, reason, ambiguous = trade_exit(
        bars, bars[i]['time'], target, short, stop, active_from)
    exit_price = raw_exit * (1 - sign * slip)
    day = bars[i]['date']
    buy = equity_charges(exit_price if short else entry, quantity, 'buy', day, intraday=True)
    sell = equity_charges(entry if short else exit_price, quantity, 'sell', day, intraday=True)
    charges = buy['total'] + sell['total']
    gross = sign * (exit_price-entry) * quantity
    exit_index = next(j for j in range(i, len(bars)) if bars[j]['time'] == exit_time)
    return dict(date=day, direction=event['direction'], pattern_bars=event['pattern_bars'],
                pattern_direction=event.get('pattern_direction',event['direction']),
                signal_time=bars[i-1]['time'], entry_time=bars[i]['time'],
                raw_entry=bars[i]['open'], entry_price=entry, target_price=target,
                stop_price=stop, stop_active_from=active_from, ambiguous_stop_target=ambiguous,
                raw_exit=raw_exit, exit_price=exit_price, exit_time=exit_time,
                exit_reason=reason, target_hit=reason == 'Target reached',
                holding_minutes=exit_index-i, quantity=quantity, gross_pnl=gross,
                charges=charges, net_pnl=gross-charges,
                gross_stock_return_pct=sign*(exit_price/entry-1)*100,
                net_capital_return_pct=(gross-charges)/capital*100,
                opening_capital=capital, closing_capital=capital+gross-charges)


def simulate(sessions, expected, *, capital=500000, leverage=1, execution_bps=2,
             target_pct=.2, stop_pct=None, stop_delay_minutes=0, reverse_direction=False):
    from scripts.backfill_nifty50_stock_minutes import valid_session
    validate_stop_delay(stop_delay_minutes)
    if not isinstance(reverse_direction, bool):
        raise ValueError('Reverse direction must be boolean')
    if (not expected or not math.isfinite(capital) or capital <= 0 or
            not math.isfinite(leverage) or not 0 < leverage <= 5 or
            not math.isfinite(execution_bps) or not 0 <= execution_bps <= 100 or
            not math.isfinite(target_pct) or not 0 < target_pct < 100 or
            (stop_pct is not None and (not math.isfinite(stop_pct) or not 0 < stop_pct < 100))):
        raise ValueError('Invalid simulation configuration')
    initial, trades, skipped, curve = capital, [], [], []
    digest = hashlib.sha256()
    for day in expected:
        record = sessions.get(day)
        if (not valid_session(day, record, ISIN) or
                record.get('instrument', {}).get('isin') != ISIN):
            raise ValueError(f'Unverified HDFCBANK minute data: {day}')
        bars = intraday_data.cached_bars(record, day, 1)
        digest.update(json.dumps([day, bars], sort_keys=True, separators=(',', ':')).encode())
        event = None
        if capital <= 0:
            reason = 'Capital exhausted'
        elif bars[0]['time'] != '09:15' or not any(b['time'] == '15:15' for b in bars):
            reason = 'Special session excluded'
        else:
            event = first_signal(bars)
            reason = 'No qualifying three-bar pattern'
        if event:
            event = dict(event, pattern_direction=event['direction'])
            if reverse_direction:
                event['direction'] = 'short' if event['direction']=='long' else 'long'
            result = execute(bars, event, capital, leverage, execution_bps,
                             target_pct=target_pct, stop_pct=stop_pct,
                             stop_delay_minutes=stop_delay_minutes)
            if result:
                trades.append(result)
                capital = result['closing_capital']
            else:
                skipped.append(dict(date=day, reason='Insufficient capital'))
        else:
            skipped.append(dict(date=day, reason=reason))
        curve.append(dict(date=day, equity=capital))
    peak, drawdown = initial, 0
    for point in curve:
        peak = max(peak, point['equity'])
        drawdown = max(drawdown, (peak-point['equity'])/peak*100)
    return dict(strategy=('HDFCBANK reversed three-bar continuation signals' if reverse_direction
                          else 'HDFCBANK three completed bar momentum continuation'),
        start=expected[0], end=expected[-1], expected_sessions=len(expected),
        starting_capital=initial, final_capital=capital, return_pct=(capital/initial-1)*100,
        max_session_close_drawdown_pct=drawdown, summary=summary(trades),
        by_direction={d: summary([t for t in trades if t['direction']==d]) for d in ('long','short')},
        by_year={y:summary([t for t in trades if t['date'][:4]==y]) for y in sorted({d[:4] for d in expected})},
        exit_counts={reason:sum(t['exit_reason']==reason for t in trades)
                     for reason in ('Target reached','Stop loss','Session exit')},
        ambiguous_stop_target_trades=sum(t['ambiguous_stop_target'] for t in trades),
        config=dict(target_pct=target_pct, cutoff='15:15', stop_loss=stop_pct, max_trades_per_day=1,
                    stop_delay_minutes=stop_delay_minutes, reverse_direction=reverse_direction,
                    leverage=leverage, execution_bps_per_side=execution_bps),
        input_sha256=digest.hexdigest(), generated_at=store.now(), fee_sources=SOURCES,
        data_source='Audited Upstox historical one-minute candles; PostgreSQL local namespace',
        assumptions=[
            'Rules fixed before observing results; thresholds are an operational definition, not a proven optimum.',
            'Bar 1: directional real body at least 60% of its high-low range.',
            'Bar 2: opposite colour, nonzero body at most 50% of bar 1 body; entire wick range inside the leading half of bar 1 range.',
            'Bar 3: same direction as bar 1, body at least 60% of its own range, close beyond bar 1 high (long) or low (short).',
            'Enter at next minute open after all three bars close; first qualifying signal chooses long or short; at most one combined trade per day. No signal means no trade.',
            ('Reverse the pattern direction at entry: bullish pattern enters short, bearish pattern enters long; entry time unchanged. Target and stop are calculated for the executed direction.' if reverse_direction else 'Execute the direction suggested by the pattern.'),
            f'Target is {target_pct:g}% of executed entry in chosen direction. Includes entry-minute target touches because entry is at open; no future candle information chooses entry.',
            ('No stop loss specified.' if stop_pct is None else f'Stop at {stop_pct:g}% against original executed entry, active from entry plus {stop_delay_minutes} minutes. Earlier breaches do not trigger an exit or a deferred exit if price recovers. If price is beyond stop at activation, exit at that minute open. Later gaps through stop exit at adverse open. If target and active stop touch within one minute with unknown order, stop wins and trade is flagged.'),
            'A stop scheduled after 15:15 never activates; retain the original entry and apply target or 15:15 exit. Target stays active throughout the stop delay.',
            'Exit remaining position at 15:15 open; no later intrabar extremes used. Standing target/stop orders at the opening print take precedence over scheduled exit. Target gap-open fills conservatively at target.',
            f'Adverse execution allowance on entry and exit, including target and stop exits. Thus target touch and realized {target_pct:g}% profit differ after execution and charges. No tick rounding, order queue or market impact simulation.',
            'Whole shares floor(current equity times leverage divided by entry); daily compounding, no overnight holdings. Margin availability/liquidation not modeled for leveraged scenarios.',
            'Trade-date Zerodha resident-individual intraday fee model; contract-note rounding, AMC, income tax and auto-square-off charges excluded.',
            'Direction subtotals contribute to one combined account; not separate long-only and short-only portfolios. Drawdown uses session-close equity, not intratrade equity.',
            'Already inspected historical period; exploratory backtest, not an untouched out-of-sample test.'
        ], trades=trades, skipped=skipped, curve=curve)
