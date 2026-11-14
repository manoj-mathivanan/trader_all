"""One-minute mother-bar breakout, either direction, without hindsight entries."""
import hashlib
import json
import math
import statistics

from core.execution.zerodha import equity_charges, SOURCES
from core.research import intraday_data, store


def inside(previous, current):
    return current['high'] < previous['high'] and current['low'] > previous['low']


def first_breakout(bars, entry_mode='breakout'):
    """Latest completed inside bar arms its mother range; first break chooses side.

    Gap opens establish direction first. If an open is within the mother range
    and both boundaries break in that minute, direction is unknowable from OHLC.
    """
    if entry_mode=='matched_confirmed':
        original=first_breakout(bars)
        if original is None or original['ambiguous']:
            return original
        i=original['index']
        outside=(bars[i]['close']>original['mother_high'] if original['direction']=='long'
                 else bars[i]['close']<original['mother_low'])
        if not outside or i+1>=len(bars) or bars[i+1]['time']>='15:15':
            return {**original,'confirmation_rejected':True}
        return {**original,'index':i+1,'raw_entry':bars[i+1]['open'],
                'confirmation_time':bars[i]['time'],'filter_event':original}
    armed = None
    for i in range(1, len(bars)):
        b = bars[i]
        if b['time'] >= '15:15':
            break
        if armed:
            mother, signal_index = armed
            if entry_mode=='confirmed':
                direction = 'long' if b['close']>mother['high'] else 'short' if b['close']<mother['low'] else None
                if direction:
                    if i+1>=len(bars) or bars[i+1]['time']>='15:15':
                        return None
                    return dict(ambiguous=False,index=i+1,direction=direction,
                                raw_entry=bars[i+1]['open'],signal_time=bars[signal_index]['time'],
                                confirmation_time=b['time'],mother_high=mother['high'],mother_low=mother['low'])
            elif b['open'] > mother['high']:
                direction, price = 'long', b['open']
            elif b['open'] < mother['low']:
                direction, price = 'short', b['open']
            else:
                up, down = b['high'] > mother['high'], b['low'] < mother['low']
                if up and down:
                    return dict(ambiguous=True, time=b['time'], signal_time=bars[signal_index]['time'])
                if not up and not down:
                    direction = None
                else:
                    direction, price = ('long',mother['high']) if up else ('short',mother['low'])
            if direction and entry_mode=='breakout':
                return dict(ambiguous=False, index=i, direction=direction, raw_entry=price,
                            signal_time=bars[signal_index]['time'], mother_high=mother['high'],
                            mother_low=mother['low'])
        # Only after this minute closes can its pattern be armed for future bars.
        if inside(bars[i-1], b):
            armed = (bars[i-1], i)
    return None


def trade(bars, event, capital, leverage, execution_bps, *, holding_minutes=180,
          failed_breakout=False, stop_pct=None, stop_entry_mode='conservative',target_pct=.2):
    short = event['direction']=='short'
    sign = -1 if short else 1
    slip = execution_bps/10000
    i = event['index']
    entry = event['raw_entry']*(1+sign*slip)
    quantity = int(capital*leverage/entry)
    if quantity < 1:
        return None
    target = entry*(1+sign*target_pct/100)
    cutoff = next(j for j,b in enumerate(bars) if b['time']=='15:15')
    last = min(i+holding_minutes, cutoff)
    stop = entry*(1-sign*stop_pct/100) if stop_pct is not None else None
    raw_exit, exit_index = bars[last]['open'], last
    reason = 'time_limit' if last==i+holding_minutes else 'day_cutoff'
    pending_failure = False
    ambiguous_stop_target = False
    entry_minute_stop_uncertain = False
    for j in range(i,last+1):
        b = bars[j]
        # The breakout boundary entry may happen after this minute's open.
        # Do not use that earlier open for a gap exit on the entry minute.
        if j>i:
            if stop is not None and (b['open']>=stop if short else b['open']<=stop):
                raw_exit,exit_index,reason=b['open'],j,'stop'
                break
            if b['open']<=target if short else b['open']>=target:
                raw_exit,exit_index,reason=target,j,'target'
                break
            if pending_failure:
                raw_exit,exit_index,reason=b['open'],j,'failed_breakout'
                break
        if j==last:
            break
        stop_touched = stop is not None and (b['high']>=stop if short else b['low']<=stop)
        target_touched = b['low']<=target if short else b['high']>=target
        if j==i and stop_touched:
            entry_minute_stop_uncertain = True
            if stop_entry_mode=='next_minute':
                stop_touched = False
        if stop_touched:
            raw_exit,exit_index,reason=stop,j,'stop'
            ambiguous_stop_target = target_touched
            break
        if target_touched:
            raw_exit,exit_index,reason=target,j,'target'
            break
        if failed_breakout:
            pending_failure = b['close']>event['mother_low'] if short else b['close']<event['mother_high']
    exit_price = raw_exit*(1-sign*slip)
    day = bars[0]['date']
    buy = equity_charges(exit_price if short else entry,quantity,'buy',day,intraday=True)
    sell = equity_charges(entry if short else exit_price,quantity,'sell',day,intraday=True)
    fees = {k:buy[k]+sell[k] for k in buy if k!='total'}
    charges = sum(fees.values())
    gross = sign*(exit_price-entry)*quantity
    return dict(date=day,direction=event['direction'],signal_time=event['signal_time'],
                confirmation_time=event.get('confirmation_time'),
                mother_high=event['mother_high'],mother_low=event['mother_low'],
                entry_time=bars[i]['time'],raw_entry=event['raw_entry'],entry_price=entry,
                target_price=target,stop_price=stop,exit_time=bars[exit_index]['time'],exit_price=exit_price,
                exit_reason=('three_hours' if reason=='time_limit' and holding_minutes==180 else reason),
                ambiguous_stop_target=ambiguous_stop_target,
                entry_minute_stop_uncertain=entry_minute_stop_uncertain,
                target_hit=reason=='target',holding_minutes=exit_index-i,quantity=quantity,
                gross_pnl=gross,charges=charges,fees=fees,net_pnl=gross-charges,
                gross_stock_return_pct=sign*(exit_price/entry-1)*100,
                net_capital_return_pct=(gross-charges)/capital*100,
                opening_capital=capital,closing_capital=capital+gross-charges)


def summary(trades):
    wins = [t for t in trades if t['net_pnl']>0]
    losses = [t for t in trades if t['net_pnl']<0]
    winning, losing = sum(t['net_pnl'] for t in wins), -sum(t['net_pnl'] for t in losses)
    return dict(trades=len(trades),target_hits=sum(t['target_hit'] for t in trades),
                target_hit_rate_pct=sum(t['target_hit'] for t in trades)/len(trades)*100 if trades else 0,
                net_profitable_trades=len(wins),net_win_rate_pct=len(wins)/len(trades)*100 if trades else 0,
                gross_pnl=sum(t['gross_pnl'] for t in trades),charges=sum(t['charges'] for t in trades),
                net_pnl=sum(t['net_pnl'] for t in trades),profit_factor=winning/losing if losing else None,
                avg_win_capital_pct=statistics.mean(t['net_capital_return_pct'] for t in wins) if wins else 0,
                avg_loss_capital_pct=statistics.mean(t['net_capital_return_pct'] for t in losses) if losses else 0,
                mean_net_capital_return_pct=statistics.mean(t['net_capital_return_pct'] for t in trades) if trades else 0,
                median_target_minutes=statistics.median(t['holding_minutes'] for t in trades if t['target_hit']) if any(t['target_hit'] for t in trades) else None)


def vwap_allows(bars,event,mode):
    """Only completed candles before the entry minute contribute to VWAP."""
    prior = bars[:event['index']]
    value,volume,values=0.,0.,[]
    for b in prior:
        value+=(b['high']+b['low']+b['close'])/3*b['volume']
        volume+=b['volume']
        values.append(value/volume if volume else None)
    if not values or values[-1] is None:
        return False
    sign=1 if event['direction']=='long' else -1
    if sign*(event['raw_entry']-values[-1])<=0:
        return False
    return mode=='price' or (len(values)>=6 and values[-6] is not None and sign*(values[-1]-values[-6])>0)


def simulate(sessions, expected, *, capital=500000, leverage=5, execution_bps=2,
             holding_minutes=180, vwap_filter=None, failed_breakout=False, stop_pct=None,
             stop_entry_mode='conservative',min_completed_bars=0,
             direction_filter=None,entry_mode='breakout',target_pct=.2,
             allowed_dates=None,entry_filter_name=None):
    from scripts.backfill_nifty50_stock_minutes import stock_audit
    if not expected or capital<=0 or not math.isfinite(capital) or not 0<leverage<=5 or not 0<=execution_bps<=100:
        raise ValueError('Invalid simulation configuration.')
    if (not isinstance(holding_minutes,int) or holding_minutes<1 or
            vwap_filter not in (None,'price','slope') or stop_entry_mode not in ('conservative','next_minute') or
            not isinstance(min_completed_bars,int) or min_completed_bars<0 or
            direction_filter not in (None,'long','short') or entry_mode not in ('breakout','confirmed','matched_confirmed') or
            not math.isfinite(target_pct) or not 0<target_pct<100 or
            (stop_pct is not None and (not math.isfinite(stop_pct) or not 0<stop_pct<100))):
        raise ValueError('Invalid exit or VWAP configuration.')
    initial, trades, skipped, curve = capital, [], [], []
    digest = hashlib.sha256()
    for day in expected:
        record = sessions.get(day)
        if not record:
            raise ValueError(f'Missing session: {day}')
        bars = intraday_data.cached_bars(record,day,1)
        audit = stock_audit(day,bars,'INE040A01034')
        if audit['missing_minutes'] or audit['extra_minutes'] or audit['duplicate_minutes']:
            raise ValueError(f'Incomplete session: {day}')
        digest.update(json.dumps([day,bars],sort_keys=True,separators=(',', ':')).encode())
        if capital<=0:
            skipped.append(dict(date=day,reason='Capital exhausted; no further entries'))
        elif bars[0]['time']!='09:15' or not any(b['time']=='15:15' for b in bars):
            skipped.append(dict(date=day,reason='Special session excluded'))
        else:
            event = first_breakout(bars,entry_mode)
            if not event:
                skipped.append(dict(date=day,reason='No inside-bar breakout before 15:15'))
            elif event['ambiguous']:
                skipped.append(dict(date=day,reason='Both mother boundaries crossed in same minute; first direction unknown',time=event['time']))
            elif event.get('confirmation_rejected'):
                skipped.append(dict(date=day,reason='Original first breakout did not confirm at close or next open beyond cutoff'))
            elif direction_filter and event['direction']!=direction_filter:
                skipped.append(dict(date=day,reason='First opportunity is opposite to configured direction'))
            elif event['index']<min_completed_bars:
                skipped.append(dict(date=day,reason='First breakout before required completed-bar warmup'))
            elif vwap_filter and not vwap_allows(bars,event.get('filter_event',event),vwap_filter):
                skipped.append(dict(date=day,reason='First breakout rejected by completed-candle VWAP filter'))
            elif allowed_dates is not None and day not in allowed_dates:
                skipped.append(dict(date=day,reason='First opportunity rejected by additional pre-entry filter'))
            else:
                result = trade(bars,event,capital,leverage,execution_bps,holding_minutes=holding_minutes,
                               failed_breakout=failed_breakout,stop_pct=stop_pct,stop_entry_mode=stop_entry_mode,
                               target_pct=target_pct)
                if result:
                    trades.append(result)
                    capital = result['closing_capital']
                else:
                    skipped.append(dict(date=day,reason='Insufficient capital for one share'))
        curve.append(dict(date=day,equity=capital))
    peak, drawdown = initial, 0
    for point in curve:
        peak = max(peak,point['equity'])
        drawdown = max(drawdown,(peak-point['equity'])/peak*100)
    return dict(strategy='HDFCBANK one-minute inside-bar mother-range breakout, long or short',
                start=expected[0],end=expected[-1],starting_capital=initial,final_capital=capital,
                return_pct=(capital/initial-1)*100,max_session_close_drawdown_pct=drawdown,
                config=dict(target_pct=target_pct,max_holding_minutes=holding_minutes,day_cutoff='15:15',
                            max_trades_per_day=1,leverage=leverage,execution_bps_per_side=execution_bps,
                            stop_loss=stop_pct,vwap_filter=vwap_filter,failed_breakout=failed_breakout,
                            stop_entry_mode=stop_entry_mode,min_completed_bars=min_completed_bars,
                            direction_filter=direction_filter,entry_mode=entry_mode,
                            entry_filter_name=entry_filter_name,
                            allowed_dates_sha256=hashlib.sha256(json.dumps(sorted(allowed_dates)).encode()).hexdigest() if allowed_dates is not None else None),
                summary=summary(trades),by_direction={d:summary([t for t in trades if t['direction']==d]) for d in ('long','short')},
                expected_sessions=len(expected),input_sha256=digest.hexdigest(),generated_at=store.now(),
                fee_sources=SOURCES,data_source='Audited Upstox one-minute HDFCBANK archive; PostgreSQL local namespace',
                trades=trades,skipped=skipped,curve=curve,
                assumptions=[
                    'Strict inside bar: high below previous high AND low above previous low, including wicks. Candle colours do not determine direction.',
                    'At most one trade per day: first breakout of the latest completed inside bar mother range. A newer inside bar replaces an untriggered setup. If filtered out, retain cash for that day; do not search for later opportunities.',
                    'Above mother high chooses long; below mother low chooses short. Ideal crossing fill at mother boundary; gap beyond boundary fills at open. No entry based on a future target hit.',
                    'Confirmed entry mode instead waits for a completed close outside the mother range, then enters at the NEXT minute open. Both-wick boundary touches are not ambiguous when close selects direction. Inside-bar signals can update before a confirmed breakout.',
                    'Matched-confirmed mode retains the original first breakout direction and its original VWAP eligibility; require that breakout candle to close beyond the same boundary, then enter next open. Otherwise skip the day.',
                    'Direction-only experiments skip days whose first opportunity is the other direction; they do not search for a later trade. Each direction runs its own independently compounded account.',
                    'Additional entry-filter date masks, if supplied, are independently constructed from pre-entry features; name and date-mask checksum are recorded in config. Rejected days retain cash.',
                    'An open inside the mother range followed by both boundary breaks in the same minute is ambiguous: skip the entire session; report exclusions instead of guessing direction.',
                    f'Target {target_pct:g}% from executed entry. Holding limit specified in config, capped at 15:15 open. Entry-minute target touches count when direction is unambiguous.',
                    'VWAP filter, if enabled, uses cumulative typical-price × volume through the minute BEFORE entry. Long above VWAP, short below; slope mode also requires five-minute VWAP slope aligned with direction, with six completed bars available.',
                    'Failed-breakout exit, if enabled: completed candle closes back across the broken mother boundary; exit NEXT minute open. Stop/target gap exits precede that pending market exit.',
                    'Price stop, if enabled, is a fixed percent from executed entry. Stop wins when both stop and target touch within a minute, including conservative entry-minute handling. Gap-through stops fill at adverse open. Intraminute order is not known.',
                    'stop_entry_mode next_minute is an OPTIMISTIC sensitivity only: ignore stop touches on entry minute; later minutes retain stop-first ordering. Not a recommendation to delay live stops.',
                    'No reentry, trailing or opposite-break reversal. Special sessions excluded. Rules enabled only as specified in config.',
                    'Whole shares floor(capital × leverage / entry); daily net compounding. Leverage availability, margin calls and forced liquidation are not modeled.',
                    'Execution allowance is adverse on both entry and exit, including target exits. Zero-allowance run is an idealized comparison. No tick-size/queue/market-impact simulation; touch does not guarantee a live fill.',
                    'Trade-date Zerodha intraday fees included separately; contract-note rounding, AMC, auto-square-off charges and income tax excluded.',
                    'Direction subtotals are contributions to the combined account, not independently compounded portfolios. Drawdown uses session-close equity.',
                    'Exploratory historical experiment on an already inspected period; not untouched validation.'
                ])
