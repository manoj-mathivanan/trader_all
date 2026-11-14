"""Directional and close-confirmed comparisons after the initial inside-bar study."""
import argparse
from datetime import date
import json
import math
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.research.inside_bar import simulate
from scripts.study_inside_bar import compact
from scripts.pull_nifty_minute_history import expected_calendar,persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',choices=['directions','confirmation','matched','sensitivity'])
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    output=root/'artifacts/inside_bar_followup'
    output.mkdir(parents=True,exist_ok=True)
    start,end=date(2024,11,4),date(2026,11,3)
    expected=expected_calendar(start,end)
    sessions=persisted_sessions(start,end,'INE040A01034')
    for day in expected:
        if not valid_session(day,sessions.get(day),'INE040A01034'):
            raise ValueError(f'Unverified session: {day}')
    original=json.loads((root/'artifacts/inside_bar_hdfc/hdfcbank-inside-bar-5x-2bps.json').read_text())
    if args.stage in ('directions','confirmation','matched'):
        mode={'directions':'breakout','confirmation':'confirmed','matched':'matched_confirmed'}[args.stage]
        configs=[(f'{mode}-{direction or "both"}-{vwap or "unfiltered"}',
                  dict(entry_mode=mode,direction_filter=direction,vwap_filter=vwap))
                 for vwap in (None,'slope') for direction in (None,'long','short')]
    else:
        candidates=[]
        for stage in ('directions','confirmation','matched'):
            candidates+=json.loads((output/(stage+'-comparison.json')).read_text())
        primary=max(candidates,key=lambda r:r['return_pct'])
        config={k:primary['config'][k] for k in ('entry_mode','direction_filter','vwap_filter')}
        configs=[('best-primary-1x',{**config,'leverage':1}),
                 ('best-primary-stress',{**config,'execution_bps':5}),
                 ('best-primary-ideal',{**config,'execution_bps':0})]
        # Choose using the earlier year only; later-year replay is diagnostic,
        # NOT an untouched holdout because the whole archive was inspected.
        earlier=max(candidates,key=lambda r:r['by_year']['2025']['return_pct'])
        (output/'selection.json').write_text(json.dumps({'full_period_best':primary,
              'best_by_2025':earlier,'warning':'All history already inspected. Period comparisons are retrospective diagnostics, not independent validation.'},indent=2),encoding='utf-8')
    rows=[]
    for name,config in configs:
        r=simulate(sessions,expected,**config)
        assert r['input_sha256']==original['input_sha256']
        assert len(r['trades'])+len(r['skipped'])==len(expected)
        assert math.isclose(sum(t['net_pnl'] for t in r['trades']),r['final_capital']-r['starting_capital'],abs_tol=1e-6)
        for t in r['trades']:
            assert t['signal_time']<t['entry_time']
            if t['confirmation_time']:
                assert t['confirmation_time']<t['entry_time']
            assert math.isclose(t['opening_capital']+t['net_pnl'],t['closing_capital'],abs_tol=1e-7)
            assert math.isclose(sum(t['fees'].values()),t['charges'],abs_tol=1e-7)
        (output/(name+'.json')).write_text(json.dumps(r,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        row=compact(name,r)
        rows.append(row)
        print(json.dumps({k:row[k] for k in ('name','config','trades','return_pct','net_pnl','drawdown_pct','target_hit_rate_pct','profit_factor','mean_net_notional_bps')}|{'year_returns':{year:v['return_pct'] for year,v in row['by_year'].items()}}),flush=True)
    (output/(args.stage+'-comparison.json')).write_text(json.dumps(rows,allow_nan=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
