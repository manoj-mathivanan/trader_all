"""Run the approved one-year HDFCBANK RSI/SMA/SAR experiment and export its ledger."""
import argparse
import csv
import gzip
from datetime import date, timedelta
from html import escape
import json
from pathlib import Path
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.research import intraday_data, options_history as provider, store
from core.research.intraday_indicators import ISIN, REPORT_ID, simulate
from scripts.pull_nifty_minute_history import expected_calendar, persisted_sessions
from scripts.backfill_nifty50_stock_minutes import valid_session


def fetch_session(day, output):
    """Cache a read-only provider response locally; never mutate shared market data."""
    import httpx
    path = output/('provider-'+day+'.json')
    if path.exists():
        payload = json.loads(path.read_text(encoding='utf-8'))
    else:
        with httpx.Client(timeout=45) as client:
            payload = provider.request(client, store.token(),
                f'/v3/historical-candle/{quote("NSE_EQ|"+ISIN,safe="")}/minutes/1/{day}/{day}')
        path.write_text(json.dumps(payload,allow_nan=False),encoding='utf-8')
    bars = intraday_data.normalize(payload['data']['candles'], day, 1)
    record = dict(instrument=dict(isin=ISIN, symbol='HDFCBANK'), bars=bars,
                  source='Upstox historical V3', fetched_at=store.now())
    if not valid_session(day, record, ISIN):
        raise ValueError(f'Provider did not return a complete session for {day}')
    return record


def export(report, output):
    rows = [{k:v for k,v in t.items() if k!='fees'} | {f'fee_{k}':v for k,v in t['fees'].items()} for t in report['days']]
    if rows:
        with (output/'trades.csv').open('w',newline='',encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    monthly = []
    for month in sorted({p['date'][:7] for p in report['curve'][1:]}):
        trades = [t for t in report['days'] if t['date'].startswith(month)]
        monthly.append(dict(month=month, trades=len(trades),
            targets=sum(t['outcome']=='success' for t in trades),
            gross_pnl=sum(t['gross_pnl'] for t in trades),
            charges=sum(t['charges'] for t in trades), net_pnl=sum(t['net_pnl'] for t in trades)))
    report['monthly'] = monthly
    (output/'report.json').write_text(json.dumps(report,allow_nan=False,indent=2),encoding='utf-8')
    columns = [('date','Date'),('direction','Side'),('signal_time','Signal candle'),('entry_time','Entry time'),
        ('rsi','RSI14'),('ma','SMA20'),('sar','SAR'),('quantity','Shares'),('entry_price','Entry'),
        ('target_price','Target'),('stop_price','Stop'),('skipped_candle_time','Ignored candle'),
        ('monitoring_from','Monitor from'),('exit_time','Exit minute'),('exit_side','Exit order'),
        ('exit_price','Exit'),('exit_reason','Reason'),('ambiguous_exit','Both touched'),
        ('gross_pnl','Gross P&L'),('brokerage','Brokerage'),('other_charges','Other charges'),
        ('net_pnl','Net P&L'),('closing_capital','Capital')]
    two_minute = report.get('interval_minutes') == 2
    title = '2m RSI 14 / EMA 20 / SAR / VWAP' if two_minute else 'RSI 14 / SMA 20 / SAR'
    entry_note = ('Entry times identify the 2m fill candle, not an exact tick. Orders start only after signal completion.'
                  if two_minute else 'Entry uses the signal close one minute later.')
    capital_note = (f"Starting equity ₹{report['starting_capital']:,.2f} · initial buying power ₹{report['starting_buying_power']:,.2f} at 5×."
                    if two_minute else '')
    if two_minute:
        columns = [(k,label) for k,label in columns if k!='ma']
        columns[4:4] = [('signal_close_time','Signal completed'),('entry_trigger','Entry trigger'),
                       ('entry_gap','Entry gap'),('ema','EMA20'),('vwap','VWAP'),('wick_ratio','Wicks / range')]
        if report.get('stop_active_from'):
            columns.extend([('stop_active_from','Stop enabled at'),('stop_monitoring_from','Stop monitoring from')])
    def cell(value):
        return escape('—' if value is None else f'{value:,.4f}' if isinstance(value,float) else str(value))
    head=''.join('<th>'+label+'</th>' for _,label in columns)
    body=''.join('<tr>'+''.join('<td>'+cell(t[k])+'</td>' for k,_ in columns)+'</tr>' for t in report['days'])
    assumptions=''.join('<li>'+escape(a)+'</li>' for a in report['assumptions'])
    warnings=''.join('<p class="warning">'+escape(w)+'</p>' for w in report['warnings'])
    skips=''.join('<li>'+escape(t['date']+' — '+t['reason'])+'</li>' for t in report['skipped'])
    summary = ' · '.join(f'{label}: {cell(report[key])}' for key,label in
        [('starting_capital','Initial ₹'),('final_capital','Final ₹'),('final_pnl','Net P&L ₹'),
         ('return_pct','Return %'),('trade_count','Trades'),('success_days','Targets'),
         ('total_charges','Charges ₹'),('max_drawdown_pct','Daily drawdown %')])
    html=f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HDFCBANK {title} backtest</title><style>body{{font:15px system-ui;margin:32px;color:#142d31;background:#f4f7f6}}h1{{font-size:26px}}.table{{overflow:auto;max-height:70vh;background:white}}table{{border-collapse:collapse;font-variant-numeric:tabular-nums}}th,td{{padding:10px;border-bottom:1px solid #dce3e1;white-space:nowrap;text-align:right}}th{{position:sticky;top:0;background:#164d4f;color:white}}p,li{{line-height:1.6}}.warning{{background:#fff0ce;padding:12px}}code{{overflow-wrap:anywhere}}</style>
<h1>HDFCBANK · {title}</h1><p>Requested: {report['requested_start']} → {report['requested_end']} · Actual: {report['start']} → {report['end']} · Warmup: {report['warmup_day']} · Entries strictly after {report['entry_after']} · All times IST.</p>{warnings}<p>{capital_note}</p><p>{summary}</p><p>Success means target reached. Short positions close with BUY orders. Candle times label starts. {entry_note}</p><div class="table"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div><details><summary>Rules and execution assumptions</summary><ul>{assumptions}</ul></details><details><summary>Days without trades</summary><ul>{skips}</ul></details><p>Input SHA-256: <code>{report['input_sha256']}</code></p></html>'''
    (output/'report.html').write_text(html,encoding='utf-8')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start',type=date.fromisoformat,default=date(2025,11,5))
    parser.add_argument('--end',type=date.fromisoformat,default=date(2026,11,4))
    parser.add_argument('--fetch-missing',action='store_true')
    parser.add_argument('--entry-after',default='09:45',help='Entries strictly after this IST time; indicators always run.')
    parser.add_argument('--inputs',type=Path,help='Replay frozen inputs.json.gz instead of reading the database.')
    args=parser.parse_args()
    if args.start > args.end:
        raise ValueError('Start must precede end.')
    root=Path(__file__).resolve().parents[1]
    from core.research.intraday_target import validate_entry_time
    validate_entry_time(args.entry_after)
    output=root/'artifacts'/'hdfcbank_rsi_ma_sar'/f'{args.start}_{args.end}'/('entry-after-'+args.entry_after.replace(':',''))
    output.mkdir(parents=True,exist_ok=True)
    warmup=expected_calendar(args.start-timedelta(days=14),args.start-timedelta(days=1))[-1]
    expected=expected_calendar(args.start,args.end)
    if args.inputs:
        with gzip.open(args.inputs,'rt',encoding='utf-8') as f:
            sessions=json.load(f)
    else:
        sessions=persisted_sessions(date.fromisoformat(warmup),args.end,ISIN)
    warnings=[]
    for day in [warmup,*expected]:
        if valid_session(day,sessions.get(day),ISIN):
            continue
        if args.fetch_missing:
            try:
                sessions[day]=fetch_session(day,output)
                print(f'Fetched and validated {day}',flush=True)
            except (ValueError, OSError) as exc:
                warnings.append(f'{day}: {exc}')
        if not valid_session(day,sessions.get(day),ISIN):
            # Only an unavailable trailing session can produce an explicit partial run.
            if day != expected[-1] or day == warmup:
                raise ValueError(f'Unverified session {day}; refusing to bridge an internal gap.')
            expected=expected[:-1]
            warnings.append(f'Requested final session {day} unavailable; results end at {expected[-1]}.')
    print(f'Validated {len(expected)} test sessions plus warmup {warmup}',flush=True)
    report=simulate(sessions,expected,warmup,entry_after=args.entry_after)
    report.update(requested_start=str(args.start),requested_end=str(args.end),
        coverage_complete=not warnings, warnings=warnings, generated_at=store.now(),
        data_source='Upstox historical one-minute candles; audited PostgreSQL archive plus validated local provider responses')
    with gzip.open(output/'inputs.json.gz','wt',encoding='utf-8') as f:
        json.dump({day:dict(instrument=dict(isin=ISIN, symbol='HDFCBANK'),
            bars=intraday_data.cached_bars(sessions[day],day,1)) for day in [warmup,*expected]},f,
            allow_nan=False,separators=(',', ':'))
    export(report,output)
    dashboard=root/'dashboard'/'reports'/(REPORT_ID+'.json')
    dashboard.write_text(json.dumps(report,allow_nan=False,separators=(',', ':')),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('days','skipped','curve','monthly','assumptions','fee_sources')}),flush=True)
    print(str(output/'report.html'),flush=True)


if __name__=='__main__':
    main()
