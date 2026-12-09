"""Version 4 quote-observed exits for confirmed-candle ORB/FIFO paper entries."""
from copy import deepcopy
from datetime import datetime
import logging

from core.research import store, intraday2_runner
from core.research.intraday_data import IST
from core.portfolio import open_volatile_paper as quotes_paper

logger = logging.getLogger(__name__)


def trade_key(t):
    return t['symbol'], t['entryTime']


def summarize(record):
    trades = record['trades']
    gross = sum(t['grossPnl'] for t in trades)
    fees = sum(t['charges'] for t in trades)
    net = gross-fees
    wins = sum(t['netPnl'] > 0 for t in trades)
    capital = record['config']['capital']
    record['summary'] = dict(trades=len(trades), wins=wins, winRate=100*wins/len(trades) if trades else 0,
        gross=gross, charges=fees, net=net, equity=capital+net, returnPct=100*net/capital)


def merge_observed(result, previous):
    """Candle refreshes must never erase a quote-observed fill, including races."""
    if not previous: return result
    observed = previous.get('observedExits', [])
    by_key = {trade_key(t): t for t in result['trades']}
    for trade in observed: by_key[trade_key(trade)] = deepcopy(trade)
    result['trades'] = sorted(by_key.values(), key=lambda t: t['exitTime'])
    closed = {trade_key(t) for t in observed}
    result['positions'] = [t for t in result['positions'] if trade_key(t) not in closed]
    result['observedExits'] = deepcopy(observed)
    result['quoteBars'] = deepcopy(previous.get('quoteBars', {}))
    result['lastQuoteAt'] = previous.get('lastQuoteAt')
    summarize(result)
    return result


def mark_exits(record, observations, trends, clock):
    result = deepcopy(record)
    config = result['config']
    remaining = []
    result.setdefault('observedExits', [])
    for pos in result['positions']:
        q = observations.get(pos['symbol'], {})
        if not quotes_paper.usable(q, clock):
            remaining.append(pos)
            continue
        price, long = float(q['last_price']), pos['side'] == 'BUY'
        reason = ''
        if clock.hour*60+clock.minute >= 915: reason = 'EOD Auto Square-Off (15:15)'
        elif (price <= pos['slPrice'] if long else price >= pos['slPrice']): reason = 'Stop Loss Hit'
        elif (price >= pos['target'] if long else price <= pos['target']): reason = 'Target Achieved'
        elif config.get('s2SlMode', 'st_flip') == 'st_flip' and trends.get(pos['symbol'], {}).get('stDir') == (-1 if long else 1):
            reason = 'Supertrend Flip'
        if not reason:
            remaining.append(pos)
            continue
        trade = dict(pos, exitPrice=price, exitTime=f'{clock:%Y-%m-%d %H:%M:%S}',
                     exitObservedAt=clock.isoformat(), exitQuote=q, exitReason=reason)
        trade['grossPnl'] = (price-pos['entryPrice'])*(1 if long else -1)*pos['qty']
        trade['charges'] = quotes_paper.charges(trade)
        trade['netPnl'] = trade['grossPnl']-trade['charges']
        result['trades'].append(trade)
        result['observedExits'].append(trade)
    result['positions'] = remaining
    result['lastQuoteAt'] = clock.isoformat()
    result['updatedAt'] = clock.isoformat()
    if clock.hour*60+clock.minute >= 915 and not remaining: result['status'] = 'complete'
    summarize(result)
    return result


def tick(preset, schedule, clock, token, client):
    from core.portfolio import intraday2_paper as paper
    name = f'{paper.key(preset)}/sessions/{clock.date().isoformat()}'
    before = store.read(name)
    if not before or before['status'] != 'running' or not before['config'].get('paperQuoteExits') or not before['positions']: return
    symbols = list(dict.fromkeys(t['symbol'] for t in before['positions']))
    observations = quotes_paper.quotes(client, {s: schedule['items'][s] for s in symbols}, token)
    clock = datetime.now(IST)
    valid = {s: q for s, q in observations.items() if quotes_paper.usable(q, clock)}
    quote_bars = deepcopy(before.get('quoteBars', {}))
    for symbol, q in valid.items():
        bars = quote_bars.setdefault(symbol, [])
        price, minute = float(q['last_price']), clock.strftime('%H:%M')
        if bars and bars[-1]['time'] == minute:
            bars[-1].update(high=max(bars[-1]['high'], price), low=min(bars[-1]['low'], price), close=price)
        else: bars.append(dict(date=clock.date().isoformat(),time=minute,open=price,high=price,low=price,close=price,volume=0))
    trends = {}
    if before['config'].get('s2SlMode', 'st_flip') == 'st_flip' and valid:
        inputs = []
        for symbol in valid:
            item = schedule['items'][symbol]
            # Completed exchange candles take precedence over sampled minute bars.
            current = {b['time']: b for b in quote_bars.get(symbol, [])}
            current.update({b['time']: b for b in store.read(f"{paper.MARKET}/{item['isin']}/{clock.date().isoformat()}", [])})
            history = [] if before['config'].get('indicatorHistory') == 'session' else paper.warmup(item['isin'],symbol,clock.date().isoformat())
            inputs.append((symbol, history+[current[t] for t in sorted(current)]))
        config = dict(before['config'], stocks=list(valid), indicatorsOnly=True, paper=False)
        try: trends = intraday2_runner.invoke(config, inputs)['indicators']
        except (ValueError, KeyError): logger.exception('ORB trend unavailable; quote target and stop checks remain active')
    with store.LOCK:
        latest = store.read(name)
        if not latest or latest['status'] != 'running': return
        record = mark_exits(latest, observations, trends, clock)
        record['quoteBars'] = quote_bars
        store.write(name, record)
