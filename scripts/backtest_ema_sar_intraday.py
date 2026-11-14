"""Run a configurable NSE cash-equity EMA/SAR/RSI backtest and publish its latest result."""
import argparse
from collections import defaultdict
import csv
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
from math import fsum
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.execution.zerodha import SOURCES
from core.research import store
from core.research.intraday_data import IST
from core.research.intraday_ema_sar import Config, REPORT_ID, RSI_OVERRIDE_FIELDS, simulate
from core.research.intraday_indicators import ISIN
from scripts.backfill_nifty50_stock_minutes import valid_session
from scripts.pull_nifty_minute_history import expected_calendar, persisted_sessions

OUTPUT = ROOT / 'artifacts' / 'ema_sar_rsi'
CALENDAR_START = date(2024, 10, 1)
ARCHIVE_UNIVERSE = ROOT / 'artifacts' / 'nifty50_stock_minutes_20241001_20261103' / 'universe.json'
BONUS_SOURCE = 'https://www.nseindia.com/get-quote/equity/HDFCBANK/HDFC-Bank-Limited?series=T0'


def adjustment(text):
    try:
        day, factor = text.split('=', 1)
        factor = float(factor)
        if date.fromisoformat(day).isoformat() == day and 0 < factor < float('inf'):
            return day, factor
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('Use EX_DATE=FACTOR, for example 2025-08-26=2.')


def load_inputs(args, first):
    path = args.inputs
    snapshot = OUTPUT / 'inputs' / (args.stock + '.json.gz')
    if path is None and snapshot.is_file():
        path = snapshot
    if path is not None:
        with gzip.open(path, 'rt', encoding='utf-8') as file:
            records = json.load(file)
        item = next((r['instrument'] for r in records.values()
                     if r.get('instrument', {}).get('symbol') == args.stock), None)
        if item is None or (args.isin and args.isin != item['isin']):
            raise ValueError(f'The input snapshot does not contain the requested stock {args.stock}.')
        return item, records, 'Frozen Upstox one-minute archive'

    if not store.database_enabled():
        raise ValueError('Configure the Trader PostgreSQL archive or supply --inputs for this stock.')
    if args.isin:
        item = dict(symbol=args.stock, name=args.stock, isin=args.isin)
    elif args.stock == 'HDFCBANK':
        item = dict(symbol=args.stock, name='HDFC Bank Ltd.', isin=ISIN)
    else:
        universe = (json.loads(ARCHIVE_UNIVERSE.read_text(encoding='utf-8')) if ARCHIVE_UNIVERSE.is_file()
                    else store.read('universes/nifty50', {}))
        item = next((i for i in universe.get('instruments', []) if i['symbol'] == args.stock), None)
        if item is None:
            raise ValueError('Stock is outside the archived universe. Specify its NSE equity ISIN with --isin.')
    return item, persisted_sessions(first, args.end, item['isin']), 'Upstox one-minute candles from PostgreSQL'


def validated_window(records, item, first, start, end):
    expected = expected_calendar(start, end)
    if not expected:
        raise ValueError('No exchange sessions in the requested period.')
    sessions = {}
    for day in expected_calendar(first, end):
        record = records.get(day)
        if (record and record.get('instrument', {}).get('isin') == item['isin']
                and valid_session(day, record, item['isin'])):
            sessions[day] = record['bars']
    available = [day for day in expected if day in sessions]
    if not available:
        raise ValueError('No complete minute sessions found for this stock and date range.')
    tested = expected[expected.index(available[0]):expected.index(available[-1])+1]
    missing = [day for day in tested if day not in sessions]
    if missing:
        raise ValueError(f'Incomplete sessions inside the test window ({len(missing)}): {", ".join(missing[:10])}.')
    warmup = []
    for day in reversed(expected_calendar(first, date.fromisoformat(tested[0])-timedelta(days=1))):
        if day not in sessions:
            break
        warmup.append(day)
    warnings = []
    if tested[0] != expected[0] or tested[-1] != expected[-1]:
        omitted = [day for day in expected if day < tested[0] or day > tested[-1]]
        examples = ', '.join(omitted[:5]) + ('…' if len(omitted) > 5 else '')
        warnings.append(f'Unavailable requested sessions at the window edges ({len(omitted)}) — {examples}.')
    return {day: sessions[day] for day in [*reversed(warmup), *tested]}, tested, warmup, warnings


def summarize(trades, curve, initial):
    gross = fsum(t['gross_pnl'] for t in trades)
    charges = fsum(t['charges'] for t in trades)
    final = curve[-1]['equity']
    gains = sum(t['net_pnl'] for t in trades if t['net_pnl'] > 0)
    losses = -sum(t['net_pnl'] for t in trades if t['net_pnl'] < 0)
    daily = defaultdict(float)
    for trade in trades:
        daily[trade['date']] += trade['net_pnl']
    success = sum(value > 0 for value in daily.values())
    sides = {}
    for side in ('long', 'short'):
        rows = [trade for trade in trades if trade['direction'] == side]
        sides[side] = dict(trades=len(rows), wins=sum(t['net_pnl'] > 0 for t in rows),
                           net_pnl=fsum(t['net_pnl'] for t in rows))
    return dict(trade_count=len(trades), winning_trades=sum(t['net_pnl'] > 0 for t in trades),
                trading_days=len(daily), success_days=success, failure_days=len(daily)-success,
                total_gross_pnl=gross, total_charges=charges, final_pnl=final-initial, final_capital=final,
                return_pct=(final/initial-1)*100, profit_factor=gains/losses if losses else None,
                expectancy_rupees=(final-initial)/len(trades) if trades else 0, sides=sides)


def atomic_json(path, report):
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        with temporary.open('w', encoding='utf-8') as file:
            json.dump(report, file, allow_nan=False, separators=(',', ':'))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def rsi_variant(config):
    overrides = [(name, getattr(config, name)) for name in RSI_OVERRIDE_FIELDS if getattr(config, name) is not None]
    suffix = ''.join(f'-{name.replace("_", "-")}-{abs(level)}' for name, level in overrides)
    label = ''.join(f' · {name.removesuffix("_rsi").replace("_", " ")} RSI {level:g}' for name, level in overrides)
    return suffix, label


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'Data comes from the configured Trader PostgreSQL archive or a frozen snapshot under '
        'artifacts/ema_sar_rsi/inputs. For PostgreSQL on Windows, load scripts/database_connection.ps1 '
        'and call Import-TraderDatabaseConnection. Results use the reviewed NSE calendar through 2026-11-04.'))
    parser.add_argument('--stock', type=str.upper, default='HDFCBANK')
    parser.add_argument('--isin', type=str.upper, help='Use an explicit NSE equity ISIN for archive lookup.')
    parser.add_argument('--start', type=date.fromisoformat, default=date(2024, 11, 5))
    parser.add_argument('--end', type=date.fromisoformat, default=date(2026, 11, 4))
    parser.add_argument('--inputs', type=Path, help='Replay a frozen .json.gz minute snapshot instead of PostgreSQL.')
    parser.add_argument('--comparison', action='store_true',
                        help='Publish an RSI-filtered run beside the baseline under its gap and entry time.')
    parser.add_argument('--no-rsi-filter', dest='rsi_filter', action='store_false',
                        help='Ignore RSI for entries and exits and publish in the RSI-filter-off slot.')
    parser.add_argument('--no-colour-filter', dest='colour_filter', action='store_false',
                        help='Ignore candle colour for entries and exits.')
    parser.add_argument('--exit-gap-pct', type=float, help='Gap at or below which an open trade exits.')
    parser.add_argument('--entry-before', help='Last entry boundary in IST, exclusive. Open trades keep their exit rules.')
    parser.add_argument('--price-adjustment', type=adjustment, action='append', metavar='EX_DATE=FACTOR',
                        help='Multiply archived prices before the ex-date for share sizing and fills. '
                             'Repeat for multiple events. Overrides the HDFCBANK default of 2025-08-26=2.')
    defaults = Config()
    for name, value in asdict(defaults).items():
        if name in ('rsi_filter', 'colour_filter', 'exit_gap_pct', 'entry_before'):
            continue
        help_text = {'gap_pct': 'Strict EMA-relative percentage gap. Use 0.2 for 0.2%%.',
                     'entry_after': 'First order strictly after this IST time.',
                     'exit_time': 'Flatten at the open of this IST minute.'}.get(name, 'Default %(default)s.')
        parser.add_argument('--' + name.replace('_', '-'), type=float if name in RSI_OVERRIDE_FIELDS else type(value),
                            default=value, help=help_text)
    args = parser.parse_args()

    try:
        config = Config(**{key: getattr(args, key) for key in asdict(defaults)})
        if not re.fullmatch(r'[A-Z0-9][A-Z0-9&._-]*', args.stock):
            raise ValueError('Use an NSE stock symbol, such as HDFCBANK or TCS.')
        if args.isin and not re.fullmatch(r'INE[A-Z0-9]{9}', args.isin):
            raise ValueError('Use a valid NSE equity ISIN.')
        if args.start > args.end or args.end >= datetime.now(IST).date():
            raise ValueError('Use an ordered date range ending before today in IST.')
        expected_calendar(args.start, args.end)
        first = max(CALENDAR_START, args.start-timedelta(days=14))
        item, records, source = load_inputs(args, first)
        sessions, tested, warmup, warnings = validated_window(records, item, first, args.start, args.end)
        adjustments = args.price_adjustment or ([('2025-08-26', 2)] if item['isin'] == ISIN else [])

        def fill_factor(day):
            result = 1
            for ex_date, factor in adjustments:
                if day < ex_date:
                    result *= factor
            return result

        trades, skipped, curve, drawdown = simulate(sessions, tested, config, fill_factor=fill_factor)
    except (ValueError, OSError) as error:
        parser.error(str(error))

    digest = hashlib.sha256()
    for day, bars in sessions.items():
        digest.update(json.dumps([day, bars], sort_keys=True, separators=(',', ':')).encode())
    generated = datetime.now(timezone.utc)
    report_id = REPORT_ID
    rsi_suffix, rsi_variant_label = rsi_variant(config)
    changed_entry = config.entry_after != defaults.entry_after
    entry_window = f'after {config.entry_after}'
    if config.entry_before is not None:
        entry_window += f' and before {config.entry_before}'
    if config.exit_gap_pct is not None or config.entry_before is not None or not config.colour_filter or rsi_suffix:
        report_id += f'-gap-{abs(config.gap_pct)}-entry-{config.entry_after.replace(":", "")}'
        if config.entry_before is not None:
            report_id += '-until-' + config.entry_before.replace(':', '')
        if config.exit_gap_pct is not None:
            report_id += f'-exit-gap-{abs(config.exit_gap_pct)}'
        if not config.rsi_filter:
            report_id += '-no-rsi'
        if not config.colour_filter:
            report_id += '-no-colour'
    elif not config.rsi_filter:
        report_id += '-no-rsi'
    elif args.comparison:
        # Keep the existing 0.3% report URL.
        report_id += '-comparison' if config.gap_pct == .3 and not changed_entry else f'-gap-{abs(config.gap_pct)}'
        if changed_entry:
            report_id += '-entry-' + config.entry_after.replace(':', '')
    report_id += rsi_suffix
    entry_label = f' · entries {entry_window} IST' if changed_entry or config.entry_before is not None else ''
    exit_label = f' · exit gap ≤ {config.exit_gap_pct:g}%' if config.exit_gap_pct is not None else ''
    exit_gap = config.gap_pct if config.exit_gap_pct is None else config.exit_gap_pct
    rsi_label = 'RSI' if config.rsi_filter else 'RSI filter off'
    colour_label = 'candle colour' if config.colour_filter else 'colour filter off'
    long_colour = 'a green candle and ' if config.colour_filter else ''
    short_colour = 'a red candle and ' if config.colour_filter else ''
    long_entry, short_entry = config.rsi_thresholds()
    long_exit, short_exit = config.rsi_thresholds(holding=True)
    long_rsi = f' and RSI > {long_entry:g}' if config.rsi_filter else ''
    short_rsi = f' and RSI < {short_entry:g}' if config.rsi_filter else ''
    exit_rsi = f' or RSI is ≤ {long_exit:g} for longs or ≥ {short_exit:g} for shorts' if config.rsi_filter else ''
    exit_colour = ' or the candle colour condition fails' if config.colour_filter else ''
    report = dict(id=report_id, strategy_type='ema_sar_rsi', stock=item['symbol'], isin=item['isin'],
                  stock_name=item.get('name', item['symbol']), direction='both', config=asdict(config),
                  strategy=(f'{config.interval_minutes}m EMA / SAR gap > {config.gap_pct:g}% / {rsi_label}'
                            f' / {colour_label}{exit_label}{entry_label}{rsi_variant_label}'),
                  start=tested[0], end=tested[-1], requested_start=str(args.start), requested_end=str(args.end),
                  expected_sessions=len(tested), warmup_day=warmup[-1], warmup_sessions=len(warmup),
                  generated_at=generated.isoformat(), warnings=warnings, data_source=source,
                  input_sha256=digest.hexdigest(), starting_capital=config.capital, leverage=config.leverage,
                  interval_minutes=config.interval_minutes, entry_after=config.entry_after,
                  outcome_basis='net_day_pnl', max_drawdown_pct=drawdown, days=trades, skipped=skipped,
                  curve=curve, fee_sources=SOURCES, price_adjustments=adjustments,
                  corporate_action_source=BONUS_SOURCE if item['isin'] == ISIN else None,
                  **summarize(trades, curve, config.capital), assumptions=[
        f'Complete {config.interval_minutes}-minute candles are anchored at each continuous session open. '
        'The final partial candle is dropped. Indicators carry across sessions from the warmup window.',
        f'EMA {config.ema_period} uses a simple-average seed. Wilder RSI {config.rsi_period} and Parabolic SAR '
        f'{config.sar_start:g}/{config.sar_increment:g}/{config.sar_max:g} use completed candles.',
        f'Long requires {long_colour}(EMA − SAR) / EMA > {config.gap_pct:g}%{long_rsi}. '
        f'Short requires {short_colour}(SAR − EMA) / EMA > {config.gap_pct:g}%{short_rsi}.'
        + ('' if config.rsi_filter else ' RSI is recorded for reference. The filter is disabled for entries and exits.'),
        f'Enter at the next candle open {entry_window} IST. '
        f'Exit at the next candle open when the directional gap is at or below {exit_gap:g}%{exit_rsi}{exit_colour}. '
        'One position at a time. Re-entry and a reversal at the same open are allowed.',
        f'Flatten at the source one-minute open at {config.exit_time} IST. '
        'Sessions without that minute supply indicator data only.',
        f'Whole shares use up to {config.leverage:g}× current equity, with a reserve for estimated round-trip charges. '
        'Zerodha intraday cash equity charges are modeled on both orders. Spread and additional slippage are set to zero.',
        ('Indicators use archived prices. Fill prices and share sizing restore the historical share basis with these '
         'pre-ex-date multipliers: ' + ', '.join(f'{day} ×{factor:g}' for day, factor in adjustments) + '.'
         if adjustments else 'Indicators and fills use archived prices as supplied.'),
        'Drawdown uses realized equity after each exit. The chart shows end-of-session equity.',
    ])
    output = OUTPUT / args.stock / generated.strftime('%Y%m%dT%H%M%S.%fZ')
    output.mkdir(parents=True)
    with (output / 'trades.csv').open('w', encoding='utf-8-sig', newline='') as file:
        fields = list(trades[0]) if trades else ['date', 'direction', 'entry_time', 'exit_time', 'net_pnl']
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(trades)
    atomic_json(output / 'report.json', report)
    atomic_json(ROOT / 'dashboard' / 'reports' / (report_id + '.json'), report)
    print(json.dumps({key: report[key] for key in ('stock', 'start', 'end', 'expected_sessions', 'trade_count',
          'total_gross_pnl', 'total_charges', 'final_pnl', 'final_capital', 'return_pct', 'max_drawdown_pct',
          'winning_trades', 'profit_factor', 'sides', 'warnings')}, indent=2))
    print(output)


if __name__ == '__main__':
    main()
