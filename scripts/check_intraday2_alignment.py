"""Offline FIFO/ORB entry parity with the supplied HTML's Python calculations.

Example: python -m scripts.check_intraday2_alignment --evidence <frozen JSON>
 --reference <friend HTML> --output <report JSON>

Only three reviewed function definitions are executed with mocked dependencies.
No HTTP, app startup, persistence, order placement, or live schedules are used.
Reference automatic/manual exits are outside this entry-parity comparison.
"""
import argparse
import ast
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from types import SimpleNamespace

from core.research import intraday2_runner

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def canonical_rows(rows, day):
    """Sort exact duplicate timestamps once; reject conflicting revisions/gaps."""
    found = {}
    for row in rows:
        if row['date'] > day:
            continue
        values = [row[k] for k in ('open','high','low','close','volume')]
        if any(isinstance(v, bool) or not isinstance(v, (float,int)) or not math.isfinite(v) for v in values):
            raise ValueError('Non-finite/non-numeric candle')
        if min(values[:4]) <= 0 or row['volume'] < 0 or not (
            row['low'] <= min(row['open'],row['close']) <= max(row['open'],row['close']) <= row['high']):
            raise ValueError('Invalid OHLC/volume')
        stamp = row['date'] + ' ' + row['time']
        if stamp in found and found[stamp] != row:
            raise ValueError('Conflicting candle revisions at ' + stamp)
        found[stamp] = row
    ordered = [found[k] for k in sorted(found)]
    sessions = {}
    for row in ordered:
        sessions.setdefault(row['date'], []).append(row['time'])
    expected = [f'{m//60:02}:{m%60:02}' for m in range(555, 930)]
    if day not in sessions or not any(d < day for d in sessions):
        raise ValueError('Full session and pre-session history required for ' + day)
    for date, times in sessions.items():
        if times != expected:
            raise ValueError('Incomplete/non-regular minute session ' + date)
    return ordered


def extract_functions(source):
    functions = {}
    for name in ('fetch_resampled_bars', 'evaluate_basket_signals', 'scan_nifty50_top_movers'):
        match = re.search(r'^def ' + name + r'\(.*?(?=^def |^class |^if __name__)', source, re.M | re.S)
        if not match:
            raise ValueError('Reference function missing: ' + name)
        functions[name] = compile(ast.parse(match.group()), '<reference>:' + name, 'exec')
    return functions


def reference_entries(raw, config, functions):
    """Actual reference indicator/scanner/evaluator functions on shared inputs.

    For ORB, CAPITAL follows the selected per-stock or equal-slot budget.
    Positions are retained after entry: exits never release a daily slot.
    """
    day = config['fromDate']
    symbols = config['stocks']
    clock = datetime.fromisoformat(day).replace(hour=9, minute=15, tzinfo=IST)
    rows = {}
    for s in symbols:
        rows[s] = []
        for b in raw[s]:
            stamp = datetime.fromisoformat(b['date'] + 'T' + b['time']).replace(tzinfo=IST)
            rows[s].append((b['date'], stamp.hour*60+stamp.minute,
                [int(stamp.timestamp()*1000), b['open'], b['high'], b['low'], b['close'], b['volume']]))
    quotes = {}
    for s in symbols:
        opening = next(b for b in raw[s] if b['date'] == day)
        previous = [b for b in raw[s] if b['date'] < day][-1]
        quotes[s] = dict(last_price=opening['open'], ohlc=dict(close=previous['close']), volume=0)
    fifo = config['universeFilter'] == 'fifo'
    env = dict(datetime=datetime, timedelta=timedelta, IST_TZ=IST,
        now_ist=lambda: clock, time=SimpleNamespace(time=lambda: 1000, sleep=lambda _: None),
        HIST_BARS_CACHE={}, LAST_429_BACKOFF_TS=0, REALTIME_CANDLES={}, CHART_SNAPSHOTS={},
        S1_FAST_EMA=9,S1_SLOW_EMA=20,ST_PERIOD=config['stPeriod'],ST_MULT=config['stMult'],
        TIMEFRAME_MINS=15,ORB_MINS=15,STRATEGY='orb_supertrend',
        NIFTY_50=symbols,FULL_52_RVOL_SCAN=False,RVOL_FILTER_MODE='off',MIN_RVOL=0,
        AVG_VOL_CACHE={},INDSTOCKS_BASE='https://offline.invalid',HEADERS={},
        requests=SimpleNamespace(get=lambda *a,**k: SimpleNamespace(status_code=200,json=lambda:{'data':quotes})),
        record_realtime_tick=lambda *a:None,log_msg=lambda *a:None,GAP_DIRECTION_MAP={},
        ACTIVE_BASKET=list(symbols) if fifo else [],OPEN_POSITIONS={},CLOSED_TRADES=[],LIVE_PRICES={},
        SCANNER_FILTER=config['universeFilter'],FIFO_MAX_STOCKS=5,TRADES_TODAY={},MAX_TRADES_PER_DAY=1,
        ENTRY_START_MINS=555,ENTRY_END_MINS=780,CONFIRMED_CANDLE_ENTRY=True,
        S2_TARGET_PCT=config['s2TargetPct'],CAPITAL=config['capital'] if fifo or config.get('gapCapitalMode')=='per_stock' else config['capital']/4,
        SIZING_MODE='mis_5x',place_broker_order=lambda *a:True,save_checkpoint=lambda:None,
        persist_daily_csv=lambda:None,persist_daily_charts_html=lambda:None,
        square_off_all_positions=lambda *a:None,close_position_now=lambda *a:None)
    for function in functions.values():
        exec(function, env)
    if not fifo:
        env['ACTIVE_BASKET'] = sorted(env['scan_nifty50_top_movers']({s:s for s in symbols}))
    selected = list(env['ACTIVE_BASKET']) if not fifo else None
    for minute in range(555, 796, 15):
        clock = clock.replace(hour=minute//60, minute=minute%60)
        for s in list(env['ACTIVE_BASKET']):
            visible = []
            for date, m, row in rows[s]:
                if config.get('indicatorHistory')=='session' and date < day:
                    continue
                if date < day or m < minute:
                    visible.append(row)
                elif date == day and m == minute:
                    # Only current opening price is available at the boundary.
                    visible.append([row[0],row[1],row[1],row[1],row[1],0])
            env['HIST_BARS_CACHE'][s] = (999,visible)
        env['evaluate_basket_signals']({s:s for s in symbols})
    trades = [dict(symbol=s,side=p['side'],entryTime=p['entry_time'],entryPrice=p['entry'],
        qty=p['qty'],slPrice=p['sl'],target=p['target']) for s,p in env['OPEN_POSITIONS'].items()]
    return sorted(trades,key=lambda t:(t['entryTime'],t['symbol'])), selected


def historical_comparison(entries, ledger):
    """Keep original-ledger matching separate from shared-engine matching."""
    actual={(t['symbol'],t['side']):t for t in entries}
    original={(t['Symbol'],t['Side']):t for t in ledger}
    common=sorted(actual.keys() & original.keys())
    detail=[]
    for key in common:
        a,b=actual[key],original[key]
        detail.append(dict(symbol=key[0],side=key[1],replayTime=a['entryTime'],friendTime=b['EntryTime'],
            replayPrice=a['entryPrice'],friendPrice=b['entryPrice'],priceDifference=a['entryPrice']-b['entryPrice'],
            replayQuantity=a['qty'],friendQuantity=b['qty'],
            exactEntryMatch=a['entryTime']==b['EntryTime'] and abs(a['entryPrice']-b['entryPrice'])<.011 and a['qty']==b['qty']))
    return dict(friendEntries=len(ledger),replayEntries=len(entries),stockDirectionMatches=len(common),
        exactEntryMatches=sum(t['exactEntryMatch'] for t in detail),
        missingFromReplay=[dict(symbol=k[0],side=k[1]) for k in sorted(original.keys()-actual.keys())],
        extraInReplay=[dict(symbol=k[0],side=k[1]) for k in sorted(actual.keys()-original.keys())],
        matchedDetails=detail,
        allEntriesMatch=len(actual)==len(original)==len(common) and all(t['exactEntryMatch'] for t in detail))


def compare(actual, expected):
    if len(actual) != len(expected):
        return [dict(reason='count',production=len(actual),reference=len(expected))]
    errors = []
    for a,b in zip(actual,expected):
        for key in a:
            equal = abs(a[key]-b[key]) < 1e-7 if isinstance(a[key],(int,float)) else a[key] == b[key]
            if not equal:
                errors.append(dict(symbol=a['symbol'],field=key,production=a[key],reference=b[key]))
    return errors


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--reference',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--friend-audit',type=Path)
    parser.add_argument('--universe-order',choices=['saved','fallback'],default='saved')
    parser.add_argument('--reference-budget',action='store_true',help='Reconstructed effective budgets: FIFO 500k account / 5; ORB 100k per stock. Not a verified runtime manifest.')
    args=parser.parse_args()
    evidence=json.loads(args.evidence.read_text(encoding='utf-8-sig'))
    source=args.reference.read_text(encoding='utf-8-sig')
    functions=extract_functions(source)
    presets=json.loads((ROOT/'dashboard/web/intraday2-presets.json').read_text(encoding='utf-8'))
    audit=json.loads(args.friend_audit.read_text(encoding='utf-8')) if args.friend_audit else None
    fallback_match=re.search(r'FALLBACK_NIFTY_50\s*=\s*(\[.*?\])',source,re.S)
    fallback=ast.literal_eval(fallback_match[1]) if fallback_match else []
    report=dict(scope='Entry parity on our candles; original-ledger comparison is reported separately. Exits not reconstructed.',
        alignment=dict(candles='Same frozen, complete, sorted minute sessions; duplicates removed, conflicting revisions rejected',
            history='Session initialization matching the exported indicator behavior',timeframe=15,supertrend=[8,2],
            execution='Confirmed candle, next 15-minute opening price; intraminute ticks unavailable',tie=args.universe_order,
            capital='Reconstructed effective notional budgets' if args.reference_budget else 'Local preset budgets',
            targetPct=.7,allocation='FIFO five slots; ORB per-stock budget',
            unknowns=['Actual historical dynamic universe/order','Confirmed-candle toggle and clock offset',
                'Runtime target (December 8 target exits suggest a lower value than 0.7%)',
                'Exact scan instant/quote; intraminute execution prices; manual exit timing'],
            note='No historical unknown is inferred from winners. Target 0.7 is a declared source-default assumption.'),
        referenceSHA256=hashlib.sha256(source.encode()).hexdigest(),
        productionEngineSHA256=hashlib.sha256((ROOT/'core/research/intraday2_engine.cjs').read_bytes()).hexdigest(),
        referenceAdapters=['Mocked network, clock, order placement and persistence; no live orders',
            'Same current-session indicator initialization and current-bar OPEN-only visibility',
            'Reference budget follows selected allocation mode; retained positions reserve daily slots',
            'Automatic/manual exits intentionally not compared'],runs=[])
    for day in sorted(k[5:] for k in evidence if k.startswith('bars-')):
        raw={s:canonical_rows(v,day) for s,v in sorted(evidence['bars-'+day].items())}
        calendar={tuple(sorted(set(b['date'] for b in v))) for v in raw.values()}
        if len(calendar)!=1:
            raise ValueError('Symbols have different warm-up/session calendars')
        symbols=list(raw) if args.universe_order=='saved' else [s for s in fallback if s in raw][:50]
        if not symbols: raise ValueError('Requested universe is unavailable')
        raw={s:raw[s] for s in symbols}
        for preset in ('orb-fifo','orb-vwap-supertrend'):
            config=dict(evidence[preset]['sessions'][day]['config'])
            config.update(presets[preset]['settings'])
            if args.reference_budget: config['capital']=500000 if preset=='orb-fifo' else 100000
            config.update(stocks=symbols,paper=True,fromDate=day,toDate=day,paperStart=555,paperStop=915,
                          paperEntryMinutes=list(range(555,915,15)))
            result=intraday2_runner.invoke(config,raw.items())
            actual=[]
            for t in result['trades']+result['positions']:
                actual.append({k:t[k] for k in ('symbol','side','entryTime','entryPrice','qty','slPrice')})
                actual[-1]['target']=t['entryPrice']*(1+(1 if t['side']=='BUY' else -1)*config['s2TargetPct']/100)
            actual.sort(key=lambda t:(t['entryTime'],t['symbol']))
            expected,selected=reference_entries(raw,config,functions)
            differences=compare(actual,expected)
            run=dict(day=day,preset=preset,config=config,inputSHA256=digest(raw),universe=symbols,
                fallbackStocksWithoutOurCandles=[s for s in fallback if s not in evidence['bars-'+day]] if args.universe_order=='fallback' else [],
                referenceSelected=selected,productionEntries=actual,referenceEntries=expected,
                differences=differences,passed=not differences)
            if audit:
                ledger=[t for t in audit['rows'] if t['date']==day and t['port']==(8766 if preset=='orb-fifo' else 8767)]
                run['historicalComparison']=historical_comparison(actual,ledger)
                run['originalLedgerSources']=sorted({t['source'] for t in ledger})
                if ledger:
                    end=max(t['ExitTime'] for t in ledger)
                    run['observedWindowComparison']=dict(end=end,
                        limitation='Comparison through last recorded exit only; not proof of actual bot stop time.',
                        result=historical_comparison([t for t in actual if t['entryTime']<=end],ledger))
            report['runs'].append(run)
            print(day,preset,'ENGINE MATCH' if run['passed'] else 'ENGINE MISMATCH',len(actual),json.dumps(actual),flush=True)
            if audit: print('ORIGINAL LEDGER',json.dumps(run['historicalComparison']),flush=True)
    report['passed']=all(r['passed'] for r in report['runs'])
    if audit: report['originalLedgersAllMatch']=all(r['historicalComparison']['allEntriesMatch'] for r in report['runs'])
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    return 0 if report['passed'] else 1


if __name__=='__main__':
    raise SystemExit(main())
