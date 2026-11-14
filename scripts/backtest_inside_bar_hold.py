"""Apply the requested 30-minute cap to the long-only 0.2% VWAP candidate."""
from datetime import date
import hashlib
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
    output=root/'artifacts/inside_bar_hold30'
    output.mkdir(parents=True,exist_ok=True)
    start,end=date(2024,11,4),date(2026,11,3)
    expected=expected_calendar(start,end)
    sessions=persisted_sessions(start,end,'INE040A01034')
    for day in expected:
        if not valid_session(day,sessions.get(day),'INE040A01034'):
            raise ValueError(f'Unverified session: {day}')
    original=json.loads((root/'artifacts/inside_bar_followup/breakout-long-slope.json').read_text())
    rows=[]
    chosen=None
    for name,minutes,leverage in (('hold180',180,5),('hold30',30,5),('hold30-1x',30,1)):
        report=simulate(sessions,expected,direction_filter='long',vwap_filter='slope',
                        target_pct=.2,holding_minutes=minutes,leverage=leverage,execution_bps=2)
        assert report['input_sha256']==original['input_sha256']
        assert [(t['date'],t['entry_time'],t['raw_entry']) for t in report['trades']]==[(t['date'],t['entry_time'],t['raw_entry']) for t in original['trades']]
        if minutes==180:
            assert math.isclose(report['final_capital'],original['final_capital'],abs_tol=1e-7)
        assert len(report['trades'])+len(report['skipped'])==report['expected_sessions']
        capital=report['starting_capital']
        for t in report['trades']:
            assert t['holding_minutes']<=minutes
            h,m=map(int,t['entry_time'].split(':'))
            eh,em=map(int,t['exit_time'].split(':'))
            assert eh*60+em-(h*60+m)==t['holding_minutes']
            if t['exit_reason']=='time_limit':
                assert t['holding_minutes']==minutes
            assert math.isclose(t['opening_capital'],capital,abs_tol=1e-7)
            assert math.isclose(sum(t['fees'].values()),t['charges'],abs_tol=1e-7)
            assert math.isclose(t['opening_capital']+t['net_pnl'],t['closing_capital'],abs_tol=1e-7)
            capital=t['closing_capital']
        assert math.isclose(sum(t['net_pnl'] for t in report['trades']),capital-report['starting_capital'],abs_tol=1e-6)
        (output/(name+'.json')).write_text(json.dumps(report,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        row=compact(name,report)
        rows.append(row)
        print(json.dumps({k:row[k] for k in ('name','trades','target_hits','target_hit_rate_pct','net_win_rate_pct','net_pnl','return_pct','final_capital','drawdown_pct','profit_factor','exits')}|{'year_returns':{year:v['return_pct'] for year,v in row['by_year'].items()}}),flush=True)
        if name=='hold30':
            chosen=report
    (output/'comparison.json').write_text(json.dumps(rows,allow_nan=False,indent=2),encoding='utf-8')
    path=root/'artifacts/inside_bar_followup/frozen-candidate.json'
    previous=json.loads(path.read_text())
    # Preserve the earlier rule record; do not rewrite past reports or defaults.
    if previous['config']['max_holding_minutes']!=30:
        (output/'previous-candidate.json').write_text(json.dumps(previous,indent=2),encoding='utf-8')
    updated={**previous,'candidate':'breakout-long-slope-hold30',
             'config':chosen['config'],'historical_return_pct':chosen['return_pct'],
             'frozen_on_client_date':'2026-11-05',
             'source_sha256':hashlib.sha256((root/'core/research/inside_bar.py').read_bytes()).hexdigest(),
             'change_reason':'User requested 30-minute maximum hold while retaining earlier 0.2% target exits.',
             'historical_report':str(output/'hold30.json')}
    updated['config_sha256']=hashlib.sha256(json.dumps(chosen['config'],sort_keys=True,separators=(',', ':')).encode()).hexdigest()
    path.write_text(json.dumps(updated,allow_nan=False,indent=2),encoding='utf-8')
    (output/'selected-candidate.json').write_text(json.dumps(updated,allow_nan=False,indent=2),encoding='utf-8')
    print('Selected research candidate updated to 30 minutes; earlier reports retained.',flush=True)


if __name__=='__main__':
    main()
