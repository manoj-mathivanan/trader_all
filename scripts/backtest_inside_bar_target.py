"""Matched 0.2% versus 0.5% targets for the fixed long-only VWAP candidate."""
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
    root=Path(__file__).resolve().parents[1]
    output=root/'artifacts/inside_bar_target05'
    output.mkdir(parents=True,exist_ok=True)
    start,end=date(2024,11,4),date(2026,11,3)
    expected=expected_calendar(start,end)
    sessions=persisted_sessions(start,end,'INE040A01034')
    for day in expected:
        if not valid_session(day,sessions.get(day),'INE040A01034'):
            raise ValueError(f'Unverified session: {day}')
    original=json.loads((root/'artifacts/inside_bar_followup/breakout-long-slope.json').read_text())
    rows=[]
    for name,target,leverage,bps in (
            ('target02',.2,5,2),('target05',.5,5,2),
            ('target05-1x',.5,1,2),('target05-stress',.5,5,5)):
        r=simulate(sessions,expected,direction_filter='long',vwap_filter='slope',
                   target_pct=target,leverage=leverage,execution_bps=bps)
        assert r['input_sha256']==original['input_sha256']
        assert [(t['date'],t['direction'],t['entry_time'],t['raw_entry']) for t in r['trades']]==[(t['date'],t['direction'],t['entry_time'],t['raw_entry']) for t in original['trades']]
        if name=='target02':
            assert math.isclose(r['final_capital'],original['final_capital'],abs_tol=1e-7)
        assert len(r['trades'])+len(r['skipped'])==r['expected_sessions']
        capital=r['starting_capital']
        for t in r['trades']:
            assert t['holding_minutes']<=180
            assert math.isclose(t['opening_capital'],capital,abs_tol=1e-7)
            assert math.isclose(sum(t['fees'].values()),t['charges'],abs_tol=1e-7)
            capital=t['closing_capital']
        assert math.isclose(sum(t['net_pnl'] for t in r['trades']),capital-r['starting_capital'],abs_tol=1e-6)
        (output/(name+'.json')).write_text(json.dumps(r,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        row=compact(name,r)
        rows.append(row)
        print(json.dumps({k:row[k] for k in ('name','trades','target_hits','target_hit_rate_pct','net_win_rate_pct','gross_pnl','charges','net_pnl','return_pct','final_capital','drawdown_pct','profit_factor','median_target_minutes','exits')}|{'year_returns':{year:v['return_pct'] for year,v in row['by_year'].items()}}),flush=True)
    (output/'comparison.json').write_text(json.dumps(rows,allow_nan=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
