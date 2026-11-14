"""Generate the two fixed-rule short experiments for the Intraday page."""
from datetime import date
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.research.intraday_rejection import simulate
from scripts.pull_nifty_minute_history import expected_calendar, persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session


def main():
    start, end = date(2024,11,4), date(2026,11,3)
    expected = expected_calendar(start,end)
    sessions = persisted_sessions(start,end,'INE040A01034')
    for day in expected:
        if not valid_session(day,sessions.get(day),'INE040A01034'):
            raise ValueError(f'Unverified HDFCBANK minute data: {day}')
    output = Path(__file__).resolve().parents[1]/'dashboard'/'reports'
    baseline = json.loads((output/'hdfcbank-short-target.json').read_text())
    for setup in ('pullback','range'):
        report = simulate(sessions,expected,setup)
        if report['input_sha256'] != baseline['input_sha256']:
            raise ValueError('Inputs changed from the baseline. Review before publishing a comparison.')
        (output/(report['id']+'.json')).write_text(json.dumps(report,allow_nan=False,separators=(',', ':')),encoding='utf-8')
        print(json.dumps({k:v for k,v in report.items() if k not in ('days','curve','skipped','assumptions','config','fee_sources')}))


if __name__=='__main__':
    main()
