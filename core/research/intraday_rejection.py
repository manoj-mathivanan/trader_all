"""Frozen short-only experiments; signals use completed bars, fills follow signals."""
import hashlib
import json
import math
from core.execution.zerodha import equity_charges, SOURCES
from core.research import intraday_data, store

CONFIG = dict(target_pct=.2, max_stop_pct=.3, risk_pct=.25, leverage=5,
              holding_minutes=30, execution_bps_per_side=2,
              entry_windows=[['09:35', '10:30'], ['14:00', '15:00']])


def five_minutes(bars):
    result, value, volume = [], 0., 0.
    for i in range(0, len(bars)-4, 5):
        chunk = bars[i:i+5]
        for b in chunk:
            value += (b['high']+b['low']+b['close'])/3*b['volume']
            volume += b['volume']
        result.append(dict(open=chunk[0]['open'], high=max(b['high'] for b in chunk),
            low=min(b['low'] for b in chunk), close=chunk[-1]['close'],
            vwap=value/volume if volume else None, end=i+4))
    return result


def signal(candles, i, setup):
    """Return resistance/stop evidence using no candles after i."""
    if i < 6:
        return None
    c, p = candles[i], candles[i-1]
    body = abs(c['open']-c['close'])
    rejection = (c['close'] < c['open'] and
                 c['high']-max(c['open'], c['close']) >= 2*max(body, .01))
    if setup == 'pullback':
        a, b = candles[i-3:i-1]
        engulf = (p['close'] > p['open'] and c['close'] < c['open'] and
                  c['open'] >= p['close'] and c['close'] <= p['open'])
        if (c['vwap'] is not None and a['vwap'] is not None and
                c['vwap'] < a['vwap'] and c['close'] < c['vwap'] and
                b['high'] < a['high'] and b['low'] < a['low'] and
                p['close'] > p['open'] and c['high'] >= p['vwap'] and
                (engulf or rejection)):
            return dict(stop=max(p['high'], c['high']), support=min(a['low'], b['low']),
                        reason='Falling VWAP, lower highs/lows, bounce and bearish rejection')
    elif setup == 'range':
        history = candles[i-6:i]
        upper, lower = max(x['high'] for x in history), min(x['low'] for x in history)
        if ((upper-lower)/lower <= .006 and c['high'] > upper and
                c['close'] < upper and rejection):
            return dict(stop=c['high'], support=lower,
                        reason='Prior 30-minute range swept upward; bearish close back inside')
    else:
        raise ValueError('Unknown short setup.')
    return None


def execution(bars, entry_index, stop, capital, config):
    """Short next open; stop wins ambiguous bars, adverse gaps fill at open."""
    slip = config['execution_bps_per_side']/10000
    raw = bars[entry_index]['open']
    entry = raw*(1-slip)
    stop = math.ceil((stop+.01)*100-1e-9)/100
    distance = stop-entry
    if raw >= stop or distance <= 0 or distance/entry > config['max_stop_pct']/100:
        return None
    target = math.floor(entry*(1-config['target_pct']/100)*100+1e-9)/100
    # Include estimated stop slippage and fees in the sizing loss budget.
    unit_cost = equity_charges(entry, 1, 'sell', bars[0]['date'], intraday=True)['total']
    unit_cost += equity_charges(stop*(1+slip), 1, 'buy', bars[0]['date'], intraday=True)['total']
    quantity = max(0, min(int(capital*config['risk_pct']/100/(distance+stop*slip+unit_cost)),
                          int(capital*config['leverage']/entry)))
    if not quantity:
        return None
    last = min(entry_index+config['holding_minutes'], next(i for i,b in enumerate(bars) if b['time']=='15:15'))
    exit_price, exit_index, reason = bars[last]['open']*(1+slip), last, 'time'
    for j in range(entry_index, last):
        b = bars[j]
        if b['open'] >= stop or b['high'] >= stop:
            exit_price, exit_index, reason = max(stop, b['open'])*(1+slip), j, 'stop'
            break
        if b['low'] <= target:
            # Conservative adverse execution allowance even on target exits.
            exit_price, exit_index, reason = target*(1+slip), j, 'target'
            break
    # Stops active at the scheduled exit open take precedence over time exit.
    if reason == 'time' and bars[last]['open'] >= stop:
        reason = 'stop'
    buy = equity_charges(exit_price, quantity, 'buy', bars[0]['date'], intraday=True)
    sell = equity_charges(entry, quantity, 'sell', bars[0]['date'], intraday=True)
    fees = {k:buy[k]+sell[k] for k in buy if k!='total'}
    charges = sum(fees.values())
    gross = (entry-exit_price)*quantity
    return dict(date=bars[0]['date'], entry_time=bars[entry_index]['time'], entry_price=entry,
                target_price=target, stop_price=stop, exit_time=bars[exit_index]['time'],
                exit_price=exit_price, exit_reason=reason, quantity=quantity,
                outcome='success' if reason=='target' else 'failure', fees=fees, charges=charges,
                gross_pnl=gross, net_pnl=gross-charges, opening_capital=capital,
                closing_capital=capital+gross-charges)


def simulate(sessions, expected, setup, *, capital=500000, config=None):
    from scripts.pull_nifty_minute_history import audit_session
    if setup not in ('pullback', 'range'):
        raise ValueError('Unknown short setup.')
    config = {**CONFIG, **(config or {})}
    initial, days, skipped, curve = capital, [], [], [dict(date=expected[0]+' · initial', equity=capital)]
    digest = hashlib.sha256()
    for day in expected:
        if day not in sessions:
            raise ValueError(f'Missing session: {day}')
        bars = intraday_data.cached_bars(sessions[day], day, 1)
        audit = audit_session(day, bars)
        if audit['missing_minutes'] or audit['extra_minutes'] or audit['duplicate_minutes']:
            raise ValueError(f'Incomplete session: {day}')
        digest.update(json.dumps([day,bars], sort_keys=True, separators=(',', ':')).encode())
        trade = None
        if bars[0]['time']=='09:15' and any(b['time']=='15:15' for b in bars):
            candles = five_minutes(bars)
            for i, c in enumerate(candles):
                evidence = signal(candles, i, setup)
                if evidence is None:
                    continue
                # Break confirmed by a subsequent one-minute CLOSE, next open entry.
                for j in range(c['end']+1, min(c['end']+6, len(bars)-1)):
                    if bars[j]['high'] > evidence['stop']:
                        break
                    if bars[j]['close'] >= c['low']:
                        continue
                    t = bars[j+1]['time']
                    if not any(a<=t<b for a,b in config['entry_windows']):
                        break
                    candidate = execution(bars, j+1, evidence['stop'], capital, config)
                    if candidate and candidate['target_price'] > evidence['support']:
                        trade = {**candidate, 'signal_time':bars[c['end']]['time'],
                                 'entry_reason':evidence['reason']}
                    break
                if trade:
                    break
        if trade:
            days.append(trade)
            capital = trade['closing_capital']
        else:
            skipped.append(dict(date=day,reason='No eligible setup / risk or support filter; special sessions excluded'))
        curve.append(dict(date=day,equity=capital))
    gross, fees = sum(d['gross_pnl'] for d in days), sum(d['charges'] for d in days)
    peak, drawdown = initial, 0
    for point in curve:
        peak = max(peak, point['equity'])
        drawdown = max(drawdown, (peak-point['equity'])/peak*100)
    wins = sum(d['net_pnl'] for d in days if d['net_pnl']>0)
    losses = -sum(d['net_pnl'] for d in days if d['net_pnl']<0)
    return dict(id='hdfcbank-short-'+setup, direction='short', stock='HDFCBANK', stock_name='HDFC Bank Ltd.',
        strategy=('Short downtrend pullback' if setup=='pullback' else 'Short range rejection')+
                 ' · 0.2% target · rejection stop · 30-minute limit',
        start=expected[0],end=expected[-1],starting_capital=initial,leverage=config['leverage'],
        config=config,success_days=sum(d['outcome']=='success' for d in days),
        failure_days=sum(d['outcome']=='failure' for d in days),
        net_profitable_days=sum(d['net_pnl']>0 for d in days),total_gross_pnl=gross,
        total_charges=fees,final_pnl=gross-fees,final_capital=capital,
        return_pct=(capital/initial-1)*100,max_drawdown_pct=drawdown,
        profit_factor=wins/losses if losses else None,
        expectancy_rupees=(gross-fees)/len(days) if days else 0,
        expected_sessions=len(expected),input_sha256=digest.hexdigest(),fee_sources=SOURCES,
        generated_at=store.now(),data_source='Upstox historical one-minute candles; shared PostgreSQL, local namespace',
        days=days,skipped=skipped,curve=curve,exploratory=True,assumptions=[
            'Exploratory rules fixed after inspecting this period. No out-of-sample validation or established edge.',
            'One short trade per regular session. Completed five-minute candles from 09:15; session VWAP uses cumulative minute typical-price × volume.',
            'Pullback: two descending highs/lows before a green bounce; falling VWAP; bearish engulfing or upper wick >= 2× body at VWAP. Range: sweep above prior six-bar high, close back inside, bearish upper wick >= 2× body; range width <= 0.6%.',
            'Subsequent one-minute close below signal low within five minutes; invalidated on a higher high above pattern. Sell next minute open. Entry windows 09:35–10:30 and 14:00–15:00 IST, end exclusive.',
            'Target 0.2% below executed sell price. Stop above pattern high with at least ₹0.01 buffer, rounded upward to ₹0.01; maximum initial stop distance 0.3%. Target rounded down to ₹0.01 and must remain above prior support.',
            'Risk budget 0.25% of opening capital including estimated stop execution costs; exposure capped at 5×. Net results compound. Margin availability/forced liquidation and venue tick schedules are not modeled.',
            'Exit after 30 minutes or at 15:15 open, whichever is earlier. Stop takes priority if stop and target touch in the same minute; adverse stop gaps fill at open.',
            'Adverse 2 bps execution allowance on each side for combined spread/slippage, including targets. Target touches assume execution; no order-book, queue or market-impact simulation.',
            'Trade-date Zerodha intraday fees deducted separately. Excludes contract-note rounding, auto-square-off fees, AMC and income tax.',
            'No-signal days retain cash and appear in skipped sessions. Drawdown uses session-close equity, not intratrade equity.'
        ])
