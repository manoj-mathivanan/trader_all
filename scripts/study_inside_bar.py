"""Staged, declared comparisons of one-minute HDFC inside-bar risk rules."""
import argparse
from collections import Counter
from datetime import date
import json
import math
from pathlib import Path
import statistics
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.research.inside_bar import simulate,summary
from scripts.pull_nifty_minute_history import expected_calendar,persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session

STAGES={
    'vwap':[('baseline',{}),('vwap-price',{'vwap_filter':'price'}),('vwap-slope',{'vwap_filter':'slope'})],
    'holding':[(f'hold-{n}',{'holding_minutes':n}) for n in (5,15,30,60,120,180)],
    'failed':[('baseline',{}),('failed-breakout',{'failed_breakout':True})],
    'stops':[('baseline',{})]+[(f'stop-{n:g}',{'stop_pct':n}) for n in (.05,.1,.15,.2,.3)],
    'stop-sensitivity':[(f'optimistic-stop-{n:g}',{'stop_pct':n,'stop_entry_mode':'next_minute'}) for n in (.05,.1,.15,.2,.3)],
    'diagnostics':[
        ('warmup-only',{'min_completed_bars':6}),
        ('warmup-vwap-price',{'min_completed_bars':6,'vwap_filter':'price'}),
        ('vwap-slope-ideal',{'vwap_filter':'slope','execution_bps':0}),
    ],
}


def compact(name,r):
    trades=r['trades']
    by_year={}
    for year in ('2024','2025','2026'):
        ts=[t for t in trades if t['date'].startswith(year)]
        by_year[year]={**summary(ts),'return_pct':(math.prod(1+t['net_capital_return_pct']/100 for t in ts)-1)*100}
    return dict(name=name,config=r['config'],**r['summary'],return_pct=r['return_pct'],
                final_capital=r['final_capital'],drawdown_pct=r['max_session_close_drawdown_pct'],
                mean_net_notional_bps=statistics.mean(t['net_pnl']/(t['entry_price']*t['quantity'])*10000 for t in trades) if trades else None,
                by_year=by_year,by_direction=r['by_direction'],
                exits=dict(Counter(t['exit_reason'] for t in trades)),
                ambiguous_stop_target=sum(t.get('ambiguous_stop_target',False) for t in trades),
                uncertain_entry_minute_stops=sum(t.get('entry_minute_stop_uncertain',False) for t in trades),
                skipped=dict(Counter(t['reason'] for t in r['skipped'])))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=[*STAGES,'combine'])
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    output=root/'artifacts/inside_bar_study'
    output.mkdir(parents=True,exist_ok=True)
    start,end=date(2024,11,4),date(2026,11,3)
    expected=expected_calendar(start,end)
    sessions=persisted_sessions(start,end,'INE040A01034')
    for day in expected:
        if not valid_session(day,sessions.get(day),'INE040A01034'):
            raise ValueError(f'Unverified input: {day}')
    original=json.loads((root/'artifacts/inside_bar_hdfc/hdfcbank-inside-bar-5x-2bps.json').read_text())
    configs=STAGES.get(args.stage)
    if args.stage=='combine':
        # Descriptive selection using the already inspected full period. Not validation.
        candidates={s:json.loads((output/(s+'-comparison.json')).read_text()) for s in ('vwap','holding','failed','stops')}
        chosen={s:max(rows,key=lambda r:r['return_pct']) for s,rows in candidates.items()}
        combined={}
        for s in candidates:
            c=chosen[s]['config']
            for key in ('vwap_filter','holding_minutes','failed_breakout','stop_pct'):
                mapped={'holding_minutes':'max_holding_minutes','stop_pct':'stop_loss'}.get(key,key)
                value=c.get(mapped)
                if (key=='vwap_filter' and value is not None or
                    key=='holding_minutes' and value!=180 or
                    key=='failed_breakout' and value or key=='stop_pct' and value is not None):
                    combined[key]=value
        configs=[('selected-combination',combined)]
        # Also test the strongest individual change with the VWAP slope filter;
        # this checks whether direction confirmation helps the risk-control winner.
        strongest=max((row for rows in candidates.values() for row in rows),key=lambda r:r['return_pct'])
        selected={}
        for k,v in strongest['config'].items():
            mapped={'max_holding_minutes':'holding_minutes','stop_loss':'stop_pct'}.get(k,k)
            if mapped in ('holding_minutes','vwap_filter','failed_breakout','stop_pct'):
                selected[mapped]=v
        configs.append(('best-individual-plus-vwap',{**selected,'vwap_filter':'slope'}))
        configs.append(('selected-combination-1x',{**combined,'leverage':1}))
        configs.append(('selected-combination-stress',{**combined,'execution_bps':5}))
        # Test interactions with the strongest filter, without a large grid search.
        configs += [(f'vwap-hold-{n}',{'vwap_filter':'slope','holding_minutes':n}) for n in (5,15,30,60,120)]
        configs += [('vwap-failed',{'vwap_filter':'slope','failed_breakout':True})]
        configs += [(f'vwap-stop-{n:g}',{'vwap_filter':'slope','stop_pct':n}) for n in (.05,.1,.15,.2,.3)]
        (output/'selection.json').write_text(json.dumps({'chosen_individuals':chosen,'combined':combined},indent=2),encoding='utf-8')
    rows=[]
    for name,config in configs:
        r=simulate(sessions,expected,**config)
        if r['input_sha256']!=original['input_sha256']:
            raise ValueError('Inputs differ from original experiment.')
        if name in ('baseline','hold-180'):
            if not math.isclose(r['final_capital'],original['final_capital'],abs_tol=1e-7):
                raise ValueError('Original baseline no longer reproduces.')
        # Independently reconcile every saved trade and each session.
        assert len(r['trades'])+len(r['skipped'])==len(expected)
        assert math.isclose(sum(t['net_pnl'] for t in r['trades']),r['final_capital']-r['starting_capital'],abs_tol=1e-6)
        for t in r['trades']:
            assert t['signal_time']<t['entry_time']
            assert t['holding_minutes']<=r['config']['max_holding_minutes']
            assert math.isclose(t['closing_capital'],t['opening_capital']+t['net_pnl'],abs_tol=1e-6)
            assert math.isclose(sum(t['fees'].values()),t['charges'],abs_tol=1e-7)
        (output/(name+'.json')).write_text(json.dumps(r,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        row=compact(name,r)
        rows.append(row)
        print(json.dumps({k:v for k,v in row.items() if k not in ('by_year','by_direction','skipped')}),flush=True)
    (output/(args.stage+'-comparison.json')).write_text(json.dumps(rows,allow_nan=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
