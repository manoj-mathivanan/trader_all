"""Run HDFC one-minute inside-bar experiments on the frozen two-year archive."""
from datetime import date
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.research.inside_bar import simulate,summary
from scripts.pull_nifty_minute_history import expected_calendar,persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session


def main():
    root = Path(__file__).resolve().parents[1]
    output = root/'artifacts'/'inside_bar_hdfc'
    output.mkdir(parents=True,exist_ok=True)
    start,end = date(2024,11,4),date(2026,11,3)
    expected = expected_calendar(start,end)
    sessions = persisted_sessions(start,end,'INE040A01034')
    for day in expected:
        if not valid_session(day,sessions.get(day),'INE040A01034'):
            raise ValueError(f'Unverified HDFCBANK minute data: {day}')
    baseline = json.loads((root/'dashboard/reports/hdfcbank-short-target.json').read_text())
    comparisons = []
    for leverage,bps in ((5,0),(5,2),(1,2)):
        report = simulate(sessions,expected,leverage=leverage,execution_bps=bps)
        if report['input_sha256']!=baseline['input_sha256']:
            raise ValueError('Archive differs from previously inspected baseline.')
        filename = f'hdfcbank-inside-bar-{leverage}x-{bps}bps.json'
        (output/filename).write_text(json.dumps(report,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        result = {k:v for k,v in report.items() if k not in ('trades','skipped','curve','assumptions','fee_sources')}
        result['skipped_reasons'] = {reason:sum(d['reason']==reason for d in report['skipped']) for reason in sorted({d['reason'] for d in report['skipped']})}
        result['yearly'] = {year:summary([d for d in report['trades'] if d['date'].startswith(year)]) for year in ('2024','2025','2026')}
        comparisons.append(result)
        print(json.dumps(result),flush=True)
    (output/'comparison.json').write_text(json.dumps(comparisons,allow_nan=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()
