"""Declared market-proxy, VWAP-distance, pattern-width and volume comparisons."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import sys
from urllib.parse import quote
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import httpx
from core.research import intraday_data,options_history,store
from core.research.inside_bar import first_breakout,simulate
from core.research.inside_bar_filters import features,permits
from scripts.study_inside_bar import compact
from scripts.pull_nifty_minute_history import expected_calendar,persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session

STAGES={'market':['baseline','market-sector'],'stretch':['baseline','stretch-0.2','stretch-0.3'],
        'width':['baseline','width-0.2','width-0.3'],'volume':['baseline','volume-1.5']}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=['prepare',*STAGES,'combine'])
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    output=root/'artifacts/inside_bar_entry_filters'
    output.mkdir(parents=True,exist_ok=True)
    original=json.loads((root/'artifacts/inside_bar_followup/breakout-long-slope.json').read_text())
    expected=expected_calendar(date(2024,11,4),date(2026,11,3))
    sessions=persisted_sessions(date(2024,10,1),date(2026,11,3),'INE040A01034')
    for day in sessions:
        if not valid_session(day,sessions[day],'INE040A01034'):
            raise ValueError(f'Unverified HDFCBANK session: {day}')
    if args.stage=='prepare':
        dates=[t['date'] for t in original['trades']]
        nifty=persisted_sessions(date(2024,11,4),date(2026,11,3),'INF204KB14I2')
        requests=[('BANKBEES','INF204KB15I9',day) for day in dates]
        requests += [('NIFTYBEES','INF204KB14I2',day) for day in dates if day not in nifty]
        token=store.token()
        def download(symbol,isin,day):
            path=output/(symbol.lower()+'-'+day+'.json')
            if path.exists():
                return symbol,day,json.loads(path.read_text())['bars']
            with httpx.Client(timeout=40) as client:
                payload=options_history.request(client,token,'/v3/historical-candle/'+quote('NSE_EQ|'+isin,safe='')+'/minutes/1/'+day+'/'+day)
            normalized=intraday_data.normalize(payload['data']['candles'],day,1)
            path.write_text(json.dumps(dict(source='Upstox historical V3',symbol=symbol,isin=isin,
                              bars=normalized,raw_response=payload,fetched_at=store.now()),separators=(',', ':')),encoding='utf-8')
            return symbol,day,normalized
        proxies={'BANKBEES':{},'NIFTYBEES':{d:r['bars'] for d,r in nifty.items()}}
        errors=[]
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures={pool.submit(download,*request):request for request in requests}
            for n,future in enumerate(as_completed(futures),1):
                try:
                    symbol,day,bars=future.result()
                    proxies[symbol][day]=bars
                except (ValueError,httpx.HTTPError) as e:
                    symbol,isin,day=futures[future]
                    errors.append(dict(symbol=symbol,date=day,error=str(e)))
                if n%10==0 or n==len(requests):
                    print(json.dumps({'proxy_requests_checked':n,'total':len(requests),'errors':len(errors)}),flush=True)
        result={}
        regular=[]
        candidate_dates=set(dates)
        for day in sorted(sessions):
            bars=sessions[day]['bars']
            if day in candidate_dates:
                event=first_breakout(bars)
                assert event and not event['ambiguous'] and event['direction']=='long'
                result[day]=features(bars,event,regular,{name:records.get(day) for name,records in proxies.items()})
            if bars[0]['time']=='09:15' and len(bars)==375:
                regular.append(bars)
        artifact=dict(features=result,errors=errors,source_hdfc_sha256=original['input_sha256'],
                      generated_at=store.now(),proxy_definition='NIFTYBEES and BANKBEES traded ETFs, not index VWAP',
                      missing_market_features=sum(any(v is None for v in f['market_alignment'].values()) for f in result.values()),
                      missing_volume_features=sum(f['relative_volume_5m'] is None for f in result.values()))
        (output/'features.json').write_text(json.dumps(artifact,allow_nan=False,indent=2),encoding='utf-8')
        print(json.dumps({k:v for k,v in artifact.items() if k not in ('features','errors')}),flush=True)
        return
    feature_record=json.loads((output/'features.json').read_text())
    fs=feature_record['features']
    assert feature_record['source_hdfc_sha256']==original['input_sha256']
    if args.stage=='combine':
        individual={}
        for stage in STAGES:
            rows=json.loads((output/(stage+'-comparison.json')).read_text())
            individual[stage]=max(rows,key=lambda r:r['return_pct'])
        # Baseline won total-return ranking in all four groups. Separately test
        # the two risk-oriented filters with useful trade counts, not the tiny
        # eight-trade volume sample. This selection is exploratory, not validation.
        names=['width-0.2','stretch-0.3']
        experiments=[('width-and-distance',names,5,2),('width-and-distance-1x',names,1,2),
                     ('width-and-distance-stress',names,5,5),
                     ('width-only-stress',['width-0.2'],5,5)]
        (output/'selection.json').write_text(json.dumps(individual,indent=2),encoding='utf-8')
    else:
        experiments=[(name,[name],5,2) for name in STAGES[args.stage]]
    comparisons=[]
    for name,filters,leverage,bps in experiments:
        # Unknown proxy data is excluded from BOTH market rows, preserving a
        # matched coverage comparison. Never treat missing observations as neutral.
        covered={d for d,f in fs.items() if all(v is not None for v in f['market_alignment'].values())} if args.stage=='market' or 'market-sector' in filters else set(fs)
        allowed={d for d in covered if all(permits(fs[d],n) for n in filters)}
        r=simulate(sessions,expected,direction_filter='long',vwap_filter='slope',target_pct=.2,
                   holding_minutes=180,allowed_dates=allowed,entry_filter_name=name,
                   leverage=leverage,execution_bps=bps)
        assert r['input_sha256']==original['input_sha256']
        assert {t['date'] for t in r['trades']}==allowed
        assert math.isclose(sum(t['net_pnl'] for t in r['trades']),r['final_capital']-r['starting_capital'],abs_tol=1e-6)
        r['additional_filter_rules']=filters
        r['coverage_excluded_candidates']=sorted(set(fs)-covered)
        r['feature_file_sha256']=hashlib.sha256((output/'features.json').read_bytes()).hexdigest()
        r['assumptions'] += ['Additional entry filters use only completed bars before the original candidate entry; no later opportunity search.',
             'Market/sector VWAP uses traded NIFTYBEES/BANKBEES ETFs as proxies. Last completed close must exceed session VWAP and five-minute VWAP slope must be positive.',
             'Relative volume is the latest completed session-aligned five-minute block divided by the mean same-clock block in the preceding 20 regular sessions.',
             'All comparisons are exploratory on already inspected data; selecting the best historical rule or combination is not independent validation.']
        filename=args.stage+'-'+name+'.json'
        (output/filename).write_text(json.dumps(r,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        row=compact(name,r)
        row['coverage_excluded_candidates']=r['coverage_excluded_candidates']
        comparisons.append(row)
        print(json.dumps({k:row[k] for k in ('name','trades','target_hits','target_hit_rate_pct','net_pnl','return_pct','drawdown_pct','profit_factor','mean_net_notional_bps')}|{'year_returns':{y:v['return_pct'] for y,v in row['by_year'].items()},'coverage_excluded':len(set(fs)-covered)}),flush=True)
    (output/(args.stage+'-comparison.json')).write_text(json.dumps(comparisons,allow_nan=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
