"""Run fixed-rule HDFCBANK three-bar continuation on the audited archive."""
from datetime import date
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.research.three_bar_continuation import simulate, ISIN
from scripts.pull_nifty_minute_history import expected_calendar, persisted_sessions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target-pct', type=float, default=.2)
    parser.add_argument('--stop-pct', type=float, default=None)
    parser.add_argument('--stop-delay-minutes', type=int, default=0)
    parser.add_argument('--reverse-direction', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = root/'artifacts'/'three_bar_hdfc'
    if args.target_pct != .2 or args.stop_pct is not None or args.stop_delay_minutes:
        output = output / f'target{args.target_pct:g}-stop{args.stop_pct if args.stop_pct is not None else "none"}'
    if args.stop_delay_minutes:
        output = output / f'delay{args.stop_delay_minutes}m'
    if args.reverse_direction:
        output = output / 'reversed'
    output.mkdir(parents=True, exist_ok=True)
    start, end = date(2024,11,4), date(2026,11,3)
    sessions = persisted_sessions(start, end, ISIN)
    expected = expected_calendar(start, end)
    baseline = json.loads((root/'dashboard/reports/hdfcbank-short-target.json').read_text())
    comparisons = []
    for leverage, bps in ((1,2),(1,0),(5,2)):
        report = simulate(sessions, expected, leverage=leverage, execution_bps=bps,
                          target_pct=args.target_pct, stop_pct=args.stop_pct,
                          stop_delay_minutes=args.stop_delay_minutes,
                          reverse_direction=args.reverse_direction)
        if report['input_sha256'] != baseline['input_sha256']:
            raise ValueError('Archive differs from previous audited baseline')
        name = f'hdfcbank-three-bar-{leverage}x-{bps}bps'
        (output/(name+'.json')).write_text(json.dumps(report,allow_nan=False,indent=2),encoding='utf-8')
        rows = [{k:v for k,v in t.items() if k != 'pattern_bars'} for t in report['trades']]
        if rows:
            with (output/(name+'-trades.csv')).open('w', newline='',encoding='utf-8') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
        result = {k:v for k,v in report.items() if k not in ('trades','skipped','curve','assumptions','fee_sources')}
        result['skipped_reasons'] = {r:sum(d['reason']==r for d in report['skipped']) for r in sorted({d['reason'] for d in report['skipped']})}
        comparisons.append(result)
        print(json.dumps(result),flush=True)
    (output/'comparison.json').write_text(json.dumps(comparisons,allow_nan=False,indent=2),encoding='utf-8')


if __name__ == '__main__':
    main()
