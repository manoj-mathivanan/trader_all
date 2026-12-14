"""Quote-observed reference Open Volatile paper execution. Never places orders.

The reference bot samples prices, locks gap direction, and times adverse prices
against entry. Persisted observations preserve the evidence for every fill.
Missing/stale quotes interrupt the reversal timer; no unseen ticks are invented.
"""
from copy import deepcopy
from datetime import datetime
import math
from urllib.parse import urlencode

from core.research import store, upstox
from core.research.intraday_data import IST


def quotes(client, items, token):
    url = 'https://api.upstox.com/v3/market-quote/quotes?' + urlencode(
        {'instrument_key': ','.join(item['key'] for item in items.values())})
    response = upstox.get(client, url, headers={'Authorization': 'Bearer ' + token,
                                               'Accept': 'application/json'}).json()
    if response.get('status') != 'success':
        raise ValueError('Open Volatile quotes unavailable.')
    by_key = {q.get('instrument_token'): q for q in response.get('data', {}).values()}
    fields=('last_price','prev_close_price','net_change','ohlc','volume','timestamp','last_trade_time','average_volume')
    return {s: {k:q[k] for k in fields if k in q} for s,item in items.items()
            if (q:=by_key.get(item['key'])) is not None}


def previous_close(q):
    """Use the previous session reference, never today's OHLC close (= LTP)."""
    if q.get('prev_close_price') is not None:
        value=float(q['prev_close_price'])
    elif q.get('net_change') is not None:
        value=float(q['last_price'])-float(q['net_change'])
    else:
        raise ValueError('Quote has no previous-session close reference')
    if not math.isfinite(value) or value <= 0:
        raise ValueError('Invalid previous-session close reference')
    return value


def usable(q, clock, preopen=False):
    try:
        price, previous = float(q['last_price']), previous_close(q)
        stamp = q['timestamp']
        observed = (datetime.fromtimestamp(float(stamp) / 1000, IST) if str(stamp).replace('.', '', 1).isdigit()
                    else datetime.fromisoformat(stamp).astimezone(IST))
        traded = datetime.fromtimestamp(float(q['last_trade_time']) / 1000, IST)
        feed_age = (clock-observed).total_seconds()
        trade_age = (clock-traded).total_seconds()
        # Final auction prints can precede the 09:14 selection by minutes.
        # Require today's pre-open trade and a current provider response, not
        # an impossible continuous stream of auction trades during the buffer.
        # Small provider/server clock skew must not reject a current response.
        trade_current = (traded.hour*60+traded.minute >= 540 and trade_age >= -2) if preopen else (
            traded.hour*60+traded.minute >= 555 and -2 <= trade_age <= 10)
        return (all(math.isfinite(v) and v > 0 for v in (price, previous))
                and observed.date() == clock.date() and -2 <= feed_age <= 10
                and traded.date() == clock.date() and trade_current)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False


def select_basket(observations, config, clock, averages):
    """Reference scanner: quote LTP versus prior close, seven-day daily RVOL."""
    rows = []
    fraction = min(1, max(5, clock.hour*60+clock.minute-555)/375)
    for symbol in config['stocks']:
        q = observations[symbol]
        price, previous = float(q['last_price']), previous_close(q)
        volume = float(q.get('volume') or 0)
        average = averages.get(symbol) or float(q.get('average_volume') or 0)
        rvol = volume/(average*fraction) if average > 0 else 1
        rows.append(dict(symbol=symbol, gap=(price-previous)/previous*100,
                         volume=volume, rvol=rvol, side='BUY' if price > previous else 'SELL'))
    mode, threshold = config['rvolMode'], config['minRvol']
    if mode == 'opt_a': rows = [r for r in rows if r['rvol'] >= threshold]
    elif mode == 'opt_c1': rows = [r for r in rows if r['volume'] >= threshold]
    count = {'top1_gap': 1, 'top2_gap': 2, 'top5_gap': 5}[config['universeFilter']]
    if mode == 'opt_c2':
        rows = sorted(rows, key=lambda r: -r['volume'])[:max(count*4, 8)]
        # Reference preserves universe order after identifying volume leaders.
        rows.sort(key=lambda r: config['stocks'].index(r['symbol']))
    key = (lambda r: abs(r['gap'])*r['rvol']) if mode == 'opt_b' else (lambda r: abs(r['gap']))
    return sorted([r for r in rows if r['gap'] > 0], key=key, reverse=True)[:count] + sorted(
        [r for r in rows if r['gap'] < 0], key=key, reverse=True)[:count]


def charges(t):
    buy = (t['entryPrice'] if t['side'] == 'BUY' else t['exitPrice'])*t['qty']
    sell = (t['exitPrice'] if t['side'] == 'BUY' else t['entryPrice'])*t['qty']
    brokerage = min(20, buy*.0003)+min(20, sell*.0003)
    exchange, sebi = (buy+sell)*.0000325, (buy+sell)*.000001
    return brokerage+sell*.00025+exchange+sebi+buy*.00003+(brokerage+exchange+sebi)*.18


def advance(previous, config, observations, clock, enabled, averages):
    """Pure session transition; quotes are current observations, never backfills."""
    day, minute, stamp = clock.date().isoformat(), clock.hour*60+clock.minute, clock.isoformat()
    state = deepcopy(previous) if previous else dict(day=day, config=deepcopy(config), status='running',
        trades=[], positions=[], basket=[], counts={}, reverseSince={}, candleCount=0,
        executionModel='Observed Upstox quotes; elapsed adverse-price timer; no broker orders',
        observationCount=0, lastScanAt=None)
    if state['status'] == 'complete': return state
    cfg = state['config']
    if cfg.get('s5SlMode')=='fixed_pct':
        state['executionModel']='Observed Upstox quotes; fixed percentage target and stop; no time-based exit; no broker orders'
    start, end = [int(t[:2])*60+int(t[3:]) for t in (cfg['entryStart'], cfg['entryEnd'])]
    valid = {s:q for s,q in observations.items() if usable(q,clock,minute<555)}
    last = state.get('lastObservationAt')
    # A feed outage/restart cannot establish continuous adverse prices.
    if last and (clock-datetime.fromisoformat(last)).total_seconds() > 5:
        state['reverseSince'] = {}
    scan_start = (554.0 if cfg.get('openScanStart') == '09:14' else 554.5) if start == 555 else start
    exact = minute+clock.second/60
    last_scan = state['lastScanAt']
    rescan_due = last_scan is None or cfg['rescan3m'] and (clock-datetime.fromisoformat(last_scan)).total_seconds() >= 180
    if enabled and not state['basket'] and scan_start <= exact and minute <= end and rescan_due:
        if all(s in valid for s in cfg['stocks']):
            state['basket'] = select_basket(valid, cfg, clock, averages)
            state['lastScanAt'] = stamp
            if state['basket']: state['basketLockedAt'] = stamp
    # Like the reference, entries are processed before exits; slots don't reopen
    # within this observation. Gap direction remains frozen after basket lock.
    held = {p['symbol'] for p in state['positions']}
    if enabled and start <= minute <= end and minute < 915:
        for pick in state['basket']:
            symbol = pick['symbol']
            if symbol in held or state['counts'].get(symbol,0) >= cfg['maxTradesPerDay'] or symbol not in valid: continue
            price, side = float(valid[symbol]['last_price']), pick['side']
            # Legacy reference schedules retain per-stock budgets. Independent
            # variants explicitly split their total capital across fixed slots.
            slots = {'top1_gap':2,'top2_gap':4,'top5_gap':10}[cfg['universeFilter']] if cfg.get('gapCapitalMode') == 'equal_slots' else 1
            qty = int((cfg['capital']/slots)*(5 if cfg['sizingMode']=='mis_5x' else 1)//price)
            if slots == 1: qty = max(1,qty)
            if qty <= 0: continue
            state['positions'].append(dict(symbol=symbol,date=day,side=side,qty=qty,
                entryPrice=price,entryTime=f'{day} {clock:%H:%M:%S}',entryObservedAt=stamp,
                entryQuote=valid[symbol],slPrice=price*(1+(-1 if side=='BUY' else 1)*cfg['s5SlPct']/100) if cfg.get('s5SlMode')=='fixed_pct' else 0,
                target=price*(1+(1 if side=='BUY' else -1)*cfg['s5TargetPct']/100)))
            state['counts'][symbol]=state['counts'].get(symbol,0)+1
    remaining = []
    for pos in state['positions']:
        symbol=pos['symbol']
        if symbol not in valid:
            state['reverseSince'].pop(symbol,None)
            remaining.append(pos)
            continue
        price=float(valid[symbol]['last_price'])
        long=pos['side']=='BUY'
        target=price >= pos['target'] if long else price <= pos['target']
        adverse=price < pos['entryPrice'] if long else price > pos['entryPrice']
        reason=''
        if minute >= 915: reason='EOD Auto Square-Off (15:15)'
        elif cfg.get('s5SlMode')=='fixed_pct' and (price <= pos['slPrice'] if long else price >= pos['slPrice']): reason='Stop Loss Hit'
        elif target: reason='Target Achieved'
        elif cfg.get('s5SlMode')!='fixed_pct' and adverse:
            since=state['reverseSince'].setdefault(symbol,stamp)
            if (clock-datetime.fromisoformat(since)).total_seconds() >= cfg['s5ReverseSecs']:
                reason=f"Reverse {'Below' if long else 'Above'} Entry ({cfg['s5ReverseSecs']}s SL)"
        else: state['reverseSince'].pop(symbol,None)
        if reason:
            trade=dict(pos,exitPrice=price,exitTime=f'{day} {clock:%H:%M:%S}',exitObservedAt=stamp,
                       exitQuote=valid[symbol],exitReason=reason)
            trade['grossPnl']=(price-pos['entryPrice'])*(1 if long else -1)*pos['qty']
            trade['charges']=charges(trade)
            trade['netPnl']=trade['grossPnl']-trade['charges']
            state['trades'].append(trade)
            state['reverseSince'].pop(symbol,None)
        else: remaining.append(pos)
    state['positions']=remaining
    state['observationCount']+=1
    state['lastObservationAt']=stamp
    state['updatedAt']=stamp
    state['status']='complete' if minute>=915 and not remaining else 'running'
    trades=state['trades']
    gross=sum(t['grossPnl'] for t in trades); fees=sum(t['charges'] for t in trades); net=gross-fees
    wins=sum(t['netPnl']>0 for t in trades)
    state['summary']=dict(trades=len(trades),wins=wins,winRate=100*wins/len(trades) if trades else 0,
        gross=gross,charges=fees,net=net,equity=cfg['capital']+net,returnPct=100*net/cfg['capital'])
    state['feedStatus']='current' if all(p['symbol'] in valid for p in remaining) and valid else 'waiting for fresh quotes'
    return state


def tick(preset, schedule, clock, token, client, quote_cache=None):
    from core.portfolio import intraday2_paper as paper
    base=paper.key(preset)
    name=f'{base}/sessions/{clock.date().isoformat()}'
    previous=store.read(name)
    if previous and previous['status']=='complete': return
    config=(previous or {}).get('config',schedule['config'])
    items={s:schedule['items'][s] for s in config['stocks']}
    averages={}
    if config['rvolMode'] in ('opt_a','opt_b') and not (previous or {}).get('basket'):
        for symbol,item in items.items():
            totals={}
            for bar in paper.warmup(item['isin'],symbol,clock.date().isoformat()):
                totals[bar['date']]=totals.get(bar['date'],0)+bar['volume']
            values=[totals[d] for d in sorted(totals)[-7:]]
            averages[symbol]=sum(values)/len(values) if values else 0
    basket=(previous or {}).get('basket',[])
    quote_items={s:items[s] for s in {p['symbol'] for p in basket}} if basket else items
    cache_key=tuple(sorted(i['key'] for i in quote_items.values()))
    cached=quote_cache.get(cache_key) if quote_cache is not None else None
    if cached:
        observations,clock=cached
    else:
        observations=quotes(client,quote_items,token)
        clock=datetime.now(IST)
        if quote_cache is not None: quote_cache[cache_key]=(observations,clock)
    record=advance(previous,config,observations,clock,schedule['enabled'],averages)
    record['instruments']={s:i['isin'] for s,i in items.items()}
    with store.LOCK:
        if store.read(base)!=schedule: return
        store.write(name,record)
        if not previous:
            store.write(base+'/days',[record['day'],*store.read(base+'/days',[])])
        # A separate minute document keeps the session small and the quote evidence reviewable.
        evidence=f"{base}/observations/{record['day']}/{clock:%H%M}"
        values=store.read(evidence,[])
        values.append(dict(observedAt=clock.isoformat(),quotes=observations))
        store.write(evidence,values)


def chart(preset, day, symbol):
    from core.portfolio import intraday2_paper as paper
    prefix=f'{paper.key(preset)}/observations/{day}/'
    bars=[]
    for minute in range(555, 931):
        rows=store.read(prefix+f'{minute//60:02}{minute%60:02}',[])
        prices=[float(r['quotes'][symbol]['last_price']) for r in rows if symbol in r['quotes']]
        if not prices: continue
        stamp=f'{minute//60:02}:{minute%60:02}'
        bars.append(dict(date=day,time=stamp,timestamp=int(datetime.fromisoformat(f'{day}T{stamp}:00+05:30').timestamp()*1000),
            open=prices[0],high=max(prices),low=min(prices),close=prices[-1],volume=0))
    return bars
