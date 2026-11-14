"""Compare serial top-ten minute scanners with/without the 1.5x volume filter."""
from collections import deque
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.execution.zerodha import SOURCES
from core.research import store
from core.research.intraday_target import instruments
from core.research.inside_bar_portfolio import prepare,simulate
from scripts.study_inside_bar import compact
from scripts.pull_nifty_minute_history import expected_calendar,persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session

WEIGHTS=[('HDFCBANK',9.95),('ICICIBANK',9.39),('RELIANCE',7.30),('BHARTIARTL',5.63),
         ('LT',4.25),('INFY',3.92),('SBIN',3.73),('AXISBANK',3.28),('KOTAKBANK',3.19),('BAJFINANCE',2.40)]


def main():
    root=Path(__file__).resolve().parents[1]
    output=root/'artifacts/inside_bar_top10'
    output.mkdir(parents=True,exist_ok=True)
    expected=expected_calendar(date(2024,11,4),date(2026,11,3))
    catalog=instruments()
    priority=[s for s,w in WEIGHTS]
    universe=[dict(catalog[s],rank=i+1,weight_pct=w) for i,(s,w) in enumerate(WEIGHTS)]
    provenance=dict(as_of='2026-10-30',source='https://www.niftyindices.com/Factsheet/ind_nifty50.pdf',
                    selection='Fixed top ten by index weight, used retroactively',instruments=universe)
    (output/'universe.json').write_text(json.dumps(provenance,indent=2),encoding='utf-8')
    prepared={}
    hashes={}
    issues=[]
    for item in universe:
        symbol,isin=item['symbol'],item['isin']
        sessions=persisted_sessions(date(2024,10,1),date(2026,11,3),isin)
        history=deque(maxlen=20)
        digest=hashlib.sha256()
        regular=0
        for day in sorted(sessions):
            record=sessions[day]
            if not valid_session(day,record,isin):
                issues.append(dict(date=day,symbol=symbol,reason='Incomplete/invalid stock session'))
                history.clear()
                continue
            bars=record['bars']
            digest.update(json.dumps([day,bars],sort_keys=True,separators=(',', ':')).encode())
            if len(bars)!=375 or bars[0]['time']!='09:15':
                continue
            data=prepare(day,bars,history)
            if day in expected:
                prepared.setdefault(day,{})[symbol]=data
                regular+=1
        hashes[symbol]=digest.hexdigest()
        print(json.dumps({'prepared':symbol,'regular_sessions':regular,'source_sha256':hashes[symbol]}),flush=True)
    input_sha=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()
    print('Running matched portfolio comparisons.',flush=True)
    comparisons=[]
    # First two are the requested matched comparison; 1x/stress check robustness.
    for name,rv,leverage,bps,mode in [('existing-vwap',None,5,2,'next_open'),('volume-1.5',1.5,5,2,'next_open'),
                                ('existing-vwap-1x',None,1,2,'next_open'),('volume-1.5-1x',1.5,1,2,'next_open'),
                                ('existing-vwap-stress',None,5,5,'next_open'),('volume-1.5-stress',1.5,5,5,'next_open'),
                                ('existing-vwap-boundary',None,5,2,'boundary'),('volume-1.5-boundary',1.5,5,2,'boundary')]:
        r=simulate(prepared,expected,priority,relative_volume_min=rv,leverage=leverage,execution_bps=bps,entry_mode=mode)
        r.update(input_sha256=input_sha,source_hashes=hashes,universe=provenance,
                 generated_at=store.now(),fee_sources=SOURCES,data_issues=issues)
        assert len(r['curve'])==len(expected)
        assert math.isclose(sum(t['net_pnl'] for t in r['trades']),r['final_capital']-r['starting_capital'],abs_tol=1e-6)
        assert math.isclose(sum(t['net_pnl'] for t in r['trades']),r['summary']['net_pnl'],abs_tol=1e-6)
        r['by_direction']={'long':r['summary']}
        (output/(name+'.json')).write_text(json.dumps(r,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        row=compact(name,r)
        row.update(traded_sessions=r['traded_sessions'],by_stock=r['by_stock'],counters=r['counters'])
        comparisons.append(row)
        print(json.dumps({k:row[k] for k in ('name','trades','target_hits','target_hit_rate_pct','net_profitable_trades','net_win_rate_pct','net_pnl','return_pct','final_capital','drawdown_pct','profit_factor')}|{'traded_sessions':r['traded_sessions'],'year_returns':{y:v['return_pct'] for y,v in row['by_year'].items()}}),flush=True)
        (output/'comparison.json').write_text(json.dumps(comparisons,allow_nan=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
