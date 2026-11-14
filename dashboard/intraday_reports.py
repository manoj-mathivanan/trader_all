"""Static intraday reports shared by the local and hosted dashboards."""
from pathlib import Path
import re

from fastapi.responses import FileResponse, JSONResponse

REPORTS = Path(__file__).resolve().parent / 'reports'
PERCENT = r'[0-9]+(?:\.[0-9]+)?(?:e[+-][0-9]+)?'
EMA_SAR = re.compile(
    rf'ema-sar-rsi-intraday(?:-comparison|-no-rsi|(?:-nifty50|-niftytotalmarket)?-gap-{PERCENT}'
    rf'(?:-entry-[0-9]{{4}}(?:-until-[0-9]{{4}})?)?(?:-exit-gap-{PERCENT})?(?:-no-rsi)?(?:-no-colour)?'
    rf'(?:-entry-body-{PERCENT})?(?:-lev-{PERCENT})?(?:-max-[0-9]+)?(?:-slots-[0-9]+)?(?:-equity-{PERCENT})?'
    rf'(?:-period-[0-9]{{8}}-[0-9]{{8}})?(?:-rsi-{PERCENT})?'
    rf'(?:-(?:long|short)-(?:entry|exit)-rsi-{PERCENT}){{0,4}}'
    rf'(?:-stop-{PERCENT}(?:-trade-risk-{PERCENT})?(?:-daily-risk-{PERCENT})?)?(?:-cap-sizing-at-start)?'
    rf'(?:-partial-coverage)?)?'
)
LEGACY_IDS = {
    'hdfcbank-target', 'hdfcbank-short-target', 'hdfcbank-target02', 'hdfcbank-short-target02',
    'reliance-target02', 'reliance-short-target02', 'hdfcbank-short-pullback', 'hdfcbank-short-range',
    'hdfcbank-rsi-ma-sar', 'hdfcbank-rsi-ema-sar-vwap-2m',
}


def static_backtest(report_id):
    if report_id == 'ema-sar-rsi-variants':
        ids = sorted(path.stem for path in REPORTS.glob('ema-sar-rsi-intraday*.json')
                     if EMA_SAR.fullmatch(path.stem) and path.is_file())
        return JSONResponse({'ids': ids})
    if report_id not in LEGACY_IDS and not EMA_SAR.fullmatch(report_id):
        return JSONResponse({'detail': 'Unknown backtest.'}, status_code=404)
    report = REPORTS / (report_id + '.json')
    if not report.is_file():
        return JSONResponse({'detail': 'This backtest has not been generated.'}, status_code=404)
    return FileResponse(report, media_type='application/json')
