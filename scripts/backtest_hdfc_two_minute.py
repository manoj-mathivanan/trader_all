"""Replay the approved year's frozen minutes as 2m RSI/EMA/SAR/VWAP breakouts."""
import argparse
from datetime import date
import gzip
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.research import store
from core.research.intraday_two_minute import REPORT_ID, simulate
from scripts.backtest_hdfc_indicators import export
from scripts.pull_nifty_minute_history import expected_calendar


def main():
    root=Path(__file__).resolve().parents[1]
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs',type=Path,default=root/'artifacts/hdfcbank_rsi_ma_sar/2025-11-05_2026-11-04/inputs.json.gz')
    parser.add_argument('--equity',type=float,default=100000,help='Own capital: default ₹1 lakh gives ₹5 lakh at 5x.')
    args=parser.parse_args()
    with gzip.open(args.inputs,'rt',encoding='utf-8') as f:
        sessions=json.load(f)
    expected=expected_calendar(date(2025,11,5),date(2026,11,4))
    report=simulate(sessions,expected,'2025-11-04',capital=args.equity)
    report.update(requested_start='2025-11-05',requested_end='2026-11-04',
        coverage_complete=True,warnings=[],generated_at=store.now(),
        data_source='Audited frozen Upstox one-minute inputs aggregated into complete two-minute candles')
    output=root/'artifacts/hdfcbank_rsi_ema_sar_vwap_2m/2025-11-05_2026-11-04'/'entry-after-0945-long45-short45-stop1500-wick-off'/f'equity-{args.equity:g}'
    output.mkdir(parents=True,exist_ok=True)
    export(report,output)
    manifest=dict(inputs_path=str(args.inputs.resolve()),input_sha256=report['input_sha256'],
        config=report['config'],equity=args.equity,requested_start=report['requested_start'],requested_end=report['requested_end'])
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    (root/'dashboard/reports'/(REPORT_ID+'.json')).write_text(json.dumps(report,allow_nan=False,separators=(',', ':')),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('days','skipped','curve','monthly','assumptions','fee_sources')}),flush=True)
    print(str(output/'report.html'),flush=True)


if __name__=='__main__':
    main()
