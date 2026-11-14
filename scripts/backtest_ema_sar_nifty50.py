"""Run EMA/SAR/RSI backtests across an archived Nifty equity roster."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
from itertools import groupby
import json
from math import fsum, inf, prod
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.execution.zerodha import SOURCES
from core.research.intraday_ema_sar import (
    Config, REPORT_ID, RSI_OVERRIDE_FIELDS, entry_reserve, planned_trades, settle_trade, shares, simulate, stop_risk,
)
from scripts.backtest_ema_sar_intraday import ARCHIVE_UNIVERSE, OUTPUT, atomic_json, rsi_variant, summarize, validated_window
from scripts.pull_nifty_minute_history import expected_calendar

DEFAULT_START = date(2024, 11, 5)
DEFAULT_END = date(2026, 11, 3)


def multiplier(day, factors):
    return prod(factor for ex_date, factor in factors if day < ex_date)


def backtest_stock(job):
    item, path, basis, first, start, end, config, use_plans, stop_loss_pct = job
    symbol = item['symbol']
    with gzip.open(path, 'rt', encoding='utf-8') as file:
        records = json.load(file)
    sessions, tested, warmup, warnings = validated_window(records, item, first, start, end)
    if warnings or len(warmup) != len(expected_calendar(first, start-timedelta(days=1))):
        raise ValueError(f'{symbol} is missing sessions in the common test or warmup window.')
    del records

    # Any raw price discontinuity is removed for the indicators. Fills use the
    # original cash-equity price scale, including on the pre-action sessions.
    fills = basis.get('fill_multipliers', [])
    signals = basis.get('signal_divisors', [])
    for day, bars in sessions.items():
        divisor = multiplier(day, signals)
        if divisor != 1:
            sessions[day] = [dict(bar, **{key: bar[key]/divisor for key in ('open', 'high', 'low', 'close')})
                             for bar in bars]
    def fill_factor(day):
        return multiplier(day, fills) * multiplier(day, signals)

    with path.open('rb') as file:
        digest = hashlib.file_digest(file, 'sha256').hexdigest()
    stock = dict(stock=symbol, stock_name=item['name'], starting_capital=config.capital, input_sha256=digest)
    if use_plans:
        plans = [dict(stock=symbol, **plan) for plan in planned_trades(
            sessions, tested, config, fill_factor=fill_factor, stop_loss_pct=stop_loss_pct)]
        return stock, plans, None
    trades, _, curve, drawdown = simulate(sessions, tested, config, fill_factor=fill_factor)
    return stock_metrics(stock, trades, curve, drawdown), [dict(stock=symbol, **trade) for trade in trades], curve


def backtest_market_stock(job):
    fixed_input, stock_job = job
    if fixed_input:
        stock, ledger, curve = backtest_stock(stock_job)
        days = len(expected_calendar(stock_job[4], stock_job[5]))
        return dict(stock, coverage=dict(expected=days, verified=days, eligible=days)), ledger, curve
    from scripts.ema_sar_total_market_inputs import backtest_total_market_stock
    return backtest_total_market_stock(stock_job)


def stock_metrics(stock, trades, curve, drawdown):
    totals = summarize(trades, curve, stock['starting_capital'])
    keys = ('trade_count', 'winning_trades', 'total_gross_pnl', 'total_charges',
            'final_pnl', 'final_capital', 'return_pct')
    return dict(stock, max_drawdown_pct=drawdown, **{key: totals[key] for key in keys})


def xirr_pct(starting, ending, days):
    elapsed = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days
    # The only cash flows are the initial investment and terminal equity.
    return 100 * ((ending / starting) ** (365 / elapsed) - 1) if elapsed and ending > 0 else None


def portfolio_drawdown(trades, starting_capital):
    equity = peak = starting_capital
    drawdown = 0.
    for _, group in groupby(trades, key=lambda t: (t['date'], *exit_clock(t))):
        equity += fsum(t['net_pnl'] for t in group)
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak-equity) / peak * 100)
    return drawdown


def replay_capped(plans, stocks, days, config, entry_limit):
    """Allocate independent stock accounts in clock order with a shared entry limit."""
    equity = {row['stock']: row['starting_capital'] for row in stocks}
    open_until, filled = {}, Counter()
    by_stock, daily_pnl = defaultdict(list), defaultdict(list)
    for plan in sorted(plans, key=entry_priority):
        stock, day, time = (plan[k] for k in ('stock', 'date', 'entry_time'))
        if entry_limit is not None and filled[day] >= entry_limit:
            continue
        if (day, time, False) < open_until.get(stock, ('', '', False)):
            continue
        qty = shares(equity[stock], plan['entry_price'], plan['direction'], day, config.leverage)
        if not qty:
            continue
        trade = settle_trade(plan, qty, equity[stock])
        # This stock's equity can next be used only when its trade has closed.
        open_until[stock] = day, *exit_clock(trade)
        equity[stock] = trade['closing_capital']
        filled[day] += 1
        by_stock[stock].append(trade)
        daily_pnl[day].append(trade['net_pnl'])

    total = fsum(row['starting_capital'] for row in stocks)
    curve = [dict(date=days[0]+' · initial', equity=total)]
    for day in days:
        total += fsum(daily_pnl[day])
        curve.append(dict(date=day, equity=total))
    trades, results = [], []
    for row in stocks:
        stock = row['stock']
        ledger = by_stock[stock]
        results.append(stock_metrics(row, ledger, [{'equity': equity[stock]}],
                                     portfolio_drawdown(ledger, row['starting_capital'])))
        trades.extend(ledger)
    return results, trades, curve


def entry_priority(trade):
    return trade['date'], trade['entry_time'], -trade['gap_pct'], trade['stock']


def exit_clock(trade):
    # A touch within a minute occurs after other orders at that minute's open.
    return trade['exit_time'], not trade.get('exit_at_open', True)


def replay_shared(plans, stocks, days, config, slots, entry_limit, *, trade_risk_pct=None, daily_risk_pct=None,
                  cap_sizing_at_start=False):
    """Settle exits in clock order and reserve cash from one pool for each open trade."""
    equity = slots*config.capital
    sizing_cap = equity if cap_sizing_at_start else inf
    active, trades, by_stock = {}, [], defaultdict(list)
    by_day = defaultdict(list)
    for plan in sorted(plans, key=entry_priority):
        by_day[plan['date']].append(plan)
    curve = [dict(date=days[0]+' · initial', equity=equity)]

    def settle_exits(time):
        nonlocal equity, realized_losses
        closing = sorted((*exit_clock(plan), stock) for stock, (plan, _, _) in active.items()
                         if exit_clock(plan) <= (time, False))
        for _, _, stock in closing:
            plan, qty, reserve = active.pop(stock)
            trade = settle_trade(dict(plan, cash_reserved=reserve), qty, equity)
            equity = trade['closing_capital']
            realized_losses += max(0, -trade['net_pnl'])
            trades.append(trade)
            by_stock[stock].append(trade)

    for day in days:
        filled = 0
        realized_losses = 0.
        opening_sizing_equity = min(equity, sizing_cap)
        trade_budget = opening_sizing_equity * trade_risk_pct / 100 if trade_risk_pct is not None else None
        daily_budget = opening_sizing_equity * daily_risk_pct / 100 if daily_risk_pct is not None else None
        for plan in by_day[day]:
            if entry_limit is not None and filled >= entry_limit:
                break
            settle_exits(plan['entry_time'])
            stock = plan['stock']
            if stock in active or len(active) >= slots:
                continue
            sizing_equity = min(equity, sizing_cap)
            available = sizing_equity - fsum(reserve for _, _, reserve in active.values())
            budget = min(sizing_equity/slots, available)
            price, side = plan['entry_price'], plan['direction']
            risk_budget = trade_budget
            if daily_budget is not None:
                open_risk = fsum(p['planned_stop_risk'] for p, _, _ in active.values())
                remaining = daily_budget - realized_losses - open_risk
                risk_budget = remaining if trade_budget is None else min(trade_budget, remaining)
            stop = plan.get('stop_price')
            qty = shares(budget, price, side, day, config.leverage, risk_budget=risk_budget, stop_price=stop)
            if qty:
                reserve = entry_reserve(price, qty, side, day, config.leverage)
                if risk_budget is not None:
                    plan = dict(plan, planned_stop_risk=stop_risk(price, stop, qty, side, day))
                active[stock] = plan, qty, reserve
                filled += 1
        settle_exits(config.exit_time)
        curve.append(dict(date=day, equity=equity))

    results = []
    for row in stocks:
        ledger = by_stock[row['stock']]
        results.append(dict(stock=row['stock'], stock_name=row['stock_name'], input_sha256=row['input_sha256'],
                            trade_count=len(ledger), winning_trades=sum(t['net_pnl']>0 for t in ledger),
                            total_gross_pnl=fsum(t['gross_pnl'] for t in ledger),
                            total_charges=fsum(t['charges'] for t in ledger),
                            final_pnl=fsum(t['net_pnl'] for t in ledger)))
    return results, trades, curve


def standalone_stock_results(plans, stocks, days, config, entry_limit, **sizing):
    by_stock = defaultdict(list)
    for plan in plans:
        by_stock[plan['stock']].append(plan)
    rows = []
    for stock in stocks:
        _, trades, curve = replay_shared(by_stock[stock['stock']], [stock], days, config, 1, entry_limit, **sizing)
        drawdown = portfolio_drawdown(trades, config.capital)
        row = stock_metrics(stock, trades, curve, drawdown)
        rows.append(dict(row, xirr_pct=xirr_pct(config.capital, row['final_capital'], days)))
    return sorted(rows, key=lambda row: (-row['final_capital'], row['stock']))


def write_csv(path, rows, fields):
    with path.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--universe', type=Path, default=ARCHIVE_UNIVERSE)
    parser.add_argument('--inputs-dir', type=Path, default=OUTPUT/'inputs')
    parser.add_argument('--price-basis', type=Path, default=OUTPUT/'nifty50-price-basis.json')
    parser.add_argument('--total-market-reference', type=Path,
                        help='Use the frozen NSE daily reference and saved one-minute data for Nifty Total Market.')
    parser.add_argument('--allow-partial-coverage', action='store_true',
                        help='Allow a labeled Total Market report below 99%% verified session coverage.')
    parser.add_argument('--start', type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument('--end', type=date.fromisoformat, default=DEFAULT_END)
    parser.add_argument('--capital', type=float, default=500000, help='Initial equity per stock or shared slot.')
    parser.add_argument('--leverage', type=float, default=1, help='Maximum exposure per rupee of allocated equity.')
    parser.add_argument('--max-daily-entries', type=int, help='Maximum filled entries per day across all stocks.')
    parser.add_argument('--capital-slots', type=int, help='Use a shared pool with this many concurrent position slots.')
    parser.add_argument('--cap-sizing-at-start', action='store_true',
                        help='Exclude realized profits above starting equity from position sizing.')
    parser.add_argument('--standalone-stock-results', action='store_true',
                        help='Also replay each stock independently with the starting equity of one slot.')
    parser.add_argument('--gap-pct', type=float, default=1.8)
    parser.add_argument('--exit-gap-pct', type=float, help='Gap at or below which an open trade exits.')
    parser.add_argument('--min-entry-body-pct', type=float, default=Config.min_entry_body_pct,
                        help='Minimum absolute signal candle body as a percent of its open for new entries.')
    parser.add_argument('--stop-loss-pct', type=float, help='Intrabar stop distance as a percent of entry price.')
    parser.add_argument('--trade-risk-pct', type=float, help='Stop risk per trade as a percent of session-opening equity.')
    parser.add_argument('--daily-risk-pct', type=float, help='Combined stop risk and booked losses as a percent of session-opening equity.')
    parser.add_argument('--rsi-level', type=float, default=Config.rsi_level,
                        help='RSI threshold for both entry and exit. Default %(default)g.')
    parser.add_argument('--no-rsi-filter', dest='rsi_filter', action='store_false',
                        help='Ignore RSI for entries and exits.')
    for name in RSI_OVERRIDE_FIELDS:
        parser.add_argument('--' + name.replace('_', '-'), type=float, help='Override the corresponding RSI threshold.')
    parser.add_argument('--no-colour-filter', dest='colour_filter', action='store_false',
                        help='Ignore candle colour for entries and exits.')
    parser.add_argument('--entry-after', default='09:15')
    parser.add_argument('--entry-before', help='Last entry boundary in IST, exclusive. Open trades keep their exit rules.')
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    if args.max_daily_entries is not None and args.max_daily_entries < 1:
        parser.error('Maximum daily entries must be positive.')
    if args.capital_slots is not None and args.capital_slots < 1:
        parser.error('Capital slots must be positive.')
    if args.stop_loss_pct is not None and not 0 < args.stop_loss_pct < 100:
        parser.error('Stop-loss distance must be between zero and 100 percent.')
    capped = args.max_daily_entries is not None
    shared = args.capital_slots is not None
    risk = {key: getattr(args, key) for key in ('trade_risk_pct', 'daily_risk_pct') if getattr(args, key) is not None}
    if any(not 0 < pct <= 100 for pct in risk.values()):
        parser.error('Risk percentages must be greater than zero and at most 100.')
    if risk and (not shared or args.stop_loss_pct is None):
        parser.error('Risk budgets require shared capital slots and a price stop.')
    if args.cap_sizing_at_start and not shared:
        parser.error('Capped sizing requires shared capital slots.')
    if args.standalone_stock_results and not shared:
        parser.error('Standalone stock results supplement a shared portfolio run.')
    use_plans = capped or shared or args.stop_loss_pct is not None
    config = Config(capital=args.capital, leverage=args.leverage, gap_pct=args.gap_pct, exit_gap_pct=args.exit_gap_pct,
                    rsi_level=args.rsi_level, rsi_filter=args.rsi_filter,
                    min_entry_body_pct=args.min_entry_body_pct,
                    colour_filter=args.colour_filter,
                    entry_after=args.entry_after, entry_before=args.entry_before,
                    **{name: getattr(args, name) for name in RSI_OVERRIDE_FIELDS})
    universe = json.loads(args.universe.read_bytes())
    items = sorted(universe['instruments'], key=lambda item: item['symbol'])
    symbols = {item['symbol'] for item in items}
    total_market = args.total_market_reference is not None
    if args.allow_partial_coverage and not total_market:
        parser.error('Partial coverage is only supported for Nifty Total Market.')
    market = 'NIFTYTOTALMARKET' if total_market else 'NIFTY50'
    market_name = 'Nifty Total Market' if total_market else 'Nifty 50'
    basis = json.loads(args.price_basis.read_bytes())
    first = args.start-timedelta(days=14)
    tested = expected_calendar(args.start, args.end)
    warmup = expected_calendar(first, args.start-timedelta(days=1))
    if not total_market and (len(items) != 50 or len(symbols) != 50 or len({item['isin'] for item in items}) != 50
                             or symbols != set(basis['symbols'])):
        parser.error('The frozen universe and price-basis audit must cover the same 50 unique constituents.')
    if not tested or str(first) < basis['start'] or str(args.end) > basis['end']:
        parser.error('Use a date range and warmup covered by the price-basis audit.')

    jobs = [(item, args.inputs_dir/(item['symbol']+'.json.gz'), basis['adjustments'].get(item['symbol'], {}),
             first, args.start, args.end, config, use_plans, args.stop_loss_pct) for item in items]
    if total_market:
        from core.research import store
        if (not shared or not store.database_enabled() or len(items) < 750 or len(items) != len(symbols)
                or len(items) != len({item['isin'] for item in items})):
            parser.error('Total Market requires a frozen broad-market roster, shared capital and the minute database.')
        with gzip.open(args.total_market_reference, 'rt', encoding='utf-8') as file:
            reference = json.load(file)
        if not set([*warmup, *tested]) <= reference['sources'].keys() or not reference['symbols'].keys() <= symbols:
            parser.error('The NSE daily reference does not match the requested dates and frozen roster.')
        action_file = OUTPUT/'nifty50-corporate-actions.json'
        actions = defaultdict(set)
        for row in json.loads(action_file.read_bytes()):
            subject = row.get('subject') or ''
            if row['exDate'] and subject.startswith(('Face Value Split', 'Bonus', 'Rights', 'Demerger',
                                                     'Scheme', 'Capital', 'Consolidation')):
                actions[row['symbol']].add(datetime.strptime(row['exDate'], '%d-%b-%Y').date().isoformat())
        archive_files = defaultdict(list)
        for path in sorted((args.total_market_reference.parent/'inputs').glob('*/*.json.gz')):
            archive_files[path.parent.name].append(path)
        jobs = [(True, job) if item['symbol'] in basis['symbols'] else
                (False, (item, reference['symbols'].get(item['symbol'], {}), actions[item['symbol']],
                         str(first), str(args.start), str(args.end), config, args.stop_loss_pct,
                         archive_files[item['isin']]))
                for item, job in zip(items, jobs)]
    starting_capital = (args.capital_slots if shared else len(items))*config.capital
    stock_results, trades = [], []
    curve_dates = [tested[0]+' · initial', *tested]
    curve = [dict(date=day, equity=0.) for day in curve_dates]
    coverage = {}
    if total_market:
        coverage = {'expected': 0, 'verified': 0, 'missing': 0, 'incomplete': 0,
                    'unreconciled_prices': 0, 'eligible': 0, 'by_stock': {}}
    worker = backtest_market_stock if total_market else backtest_stock
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for metrics, ledger, stock_curve in pool.map(worker, jobs):
            if total_market:
                counts = metrics.pop('coverage')
                coverage['by_stock'][metrics['stock']] = counts
                for key, count in counts.items():
                    coverage[key] += count
            stock_results.append(metrics)
            trades.extend(ledger)
            if stock_curve is not None:
                if [point['date'] for point in stock_curve] != curve_dates:
                    raise ValueError(f'{metrics["stock"]} has an unmatched equity date.')
                for total, point in zip(curve, stock_curve):
                    total['equity'] += point['equity']
            kind = 'entry signals' if use_plans else 'trades'
            print(f'{len(stock_results):02d}/{len(items)} {metrics["stock"]} · {len(ledger)} {kind}', flush=True)
    partial_coverage = False
    warnings = []
    if total_market:
        if not coverage['expected'] or not coverage['eligible']:
            raise ValueError('No eligible Total Market sessions are available.')
        partial_coverage = coverage['verified'] / coverage['expected'] < .99
        if partial_coverage:
            detail = f"{coverage['verified']:,}/{coverage['expected']:,} expected stock-sessions verified."
            if not args.allow_partial_coverage:
                raise ValueError(f'Insufficient verified market coverage. {detail}')
            warnings.append(f'Partial market coverage. {detail} Results reflect the available data and indicator warmup.')
    sizing = dict(cap_sizing_at_start=args.cap_sizing_at_start, **risk)
    standalone = []
    if args.standalone_stock_results:
        tested_stocks = [row for row in stock_results
                         if not total_market or coverage['by_stock'][row['stock']]['expected']]
        standalone = standalone_stock_results(trades, tested_stocks, tested, config, args.max_daily_entries, **sizing)
    if shared:
        stock_results, trades, curve = replay_shared(trades, stock_results, tested, config, args.capital_slots,
                                                    args.max_daily_entries, **sizing)
    elif use_plans:
        stock_results, trades, curve = replay_capped(trades, stock_results, tested, config, args.max_daily_entries)
    trades.sort(key=lambda trade: (trade['date'], *exit_clock(trade), trade['stock']))
    stock_results.sort(key=lambda row: row['final_pnl'], reverse=True)
    trade_days = {t['date'] for t in trades}
    generated = datetime.now(timezone.utc)
    report_id = f'{REPORT_ID}-{market.lower()}-gap-{abs(config.gap_pct)}-entry-{config.entry_after.replace(":", "")}'
    entry_window = f'after {config.entry_after}'
    if config.entry_before is not None:
        report_id += '-until-' + config.entry_before.replace(':', '')
        entry_window += f' and before {config.entry_before}'
    exit_label = ''
    if config.exit_gap_pct is not None:
        report_id += f'-exit-gap-{abs(config.exit_gap_pct)}'
        exit_label = f' · exit gap ≤ {config.exit_gap_pct:g}%'
    if not config.rsi_filter:
        report_id += '-no-rsi'
    if not config.colour_filter:
        report_id += '-no-colour'
    execution_label = ''
    if config.min_entry_body_pct:
        report_id += f'-entry-body-{config.min_entry_body_pct}'
        execution_label += f' · minimum entry candle body {config.min_entry_body_pct:g}%'
    if config.leverage != 1:
        report_id += f'-lev-{config.leverage}'
        execution_label += f' · {config.leverage:g}× buying power'
    if capped:
        report_id += f'-max-{args.max_daily_entries}'
        execution_label += f' · max {args.max_daily_entries} entries/day'
    capital_meta = dict(capital_per_stock=config.capital)
    capital_rule = (f'Each stock starts with ₹{config.capital:,.0f} of independent equity and up to {config.leverage:g}× exposure. '
                    'Each account compounds its own net results. Portfolio equity is their sum, with no cash transfers or rebalancing.')
    if shared:
        report_id += f'-slots-{args.capital_slots}'
        execution_label += f' · {args.capital_slots} shared capital slots'
        capital_meta = dict(capital_slots=args.capital_slots, capital_per_slot=config.capital)
        capital_rule = (f'The {args.capital_slots} slots share ₹{starting_capital:,.0f} of starting cash equity. '
                        f'Each new position can reserve up to 1/{args.capital_slots} of current realized equity, '
                        f'limited by uncommitted cash. The reserved equity supports up to {config.leverage:g}× exposure. '
                        'Exits release cash and settle their P&L before new entries at the same time.')
    if config.capital != Config.capital:
        report_id += f'-equity-{starting_capital}'
        execution_label += f' · ₹{starting_capital:,.0f} starting equity'
    if (args.start, args.end) != (DEFAULT_START, DEFAULT_END):
        report_id += f'-period-{args.start:%Y%m%d}-{args.end:%Y%m%d}'
        execution_label += f' · {tested[0]} → {tested[-1]}'
    rsi_label = 'RSI' if config.rsi_filter else 'RSI filter off'
    if config.rsi_filter and config.rsi_level != Config.rsi_level:
        report_id += f'-rsi-{abs(config.rsi_level)}'
        rsi_label = f'RSI threshold {config.rsi_level:g}'
    rsi_suffix, rsi_variant_label = rsi_variant(config) if config.rsi_filter else ('', '')
    report_id += rsi_suffix
    if args.stop_loss_pct is not None:
        report_id += f'-stop-{args.stop_loss_pct}'
        execution_label += f' · {args.stop_loss_pct:g}% stop loss'
    if args.trade_risk_pct is not None:
        report_id += f'-trade-risk-{args.trade_risk_pct}'
        execution_label += f' · {args.trade_risk_pct:g}% risk per trade'
    if args.daily_risk_pct is not None:
        report_id += f'-daily-risk-{args.daily_risk_pct}'
        execution_label += f' · {args.daily_risk_pct:g}% daily risk budget'
    if args.cap_sizing_at_start:
        report_id += '-cap-sizing-at-start'
        execution_label += ' · sizing capped at starting equity'
        capital_rule = (f'The {args.capital_slots} slots share a sizing pool equal to the lesser of ₹{starting_capital:,.0f} '
                        'and current realized portfolio equity. Each new position can reserve up to '
                        f'1/{args.capital_slots} of that pool, limited by uncommitted cash in the pool. '
                        f'The reserve supports up to {config.leverage:g}× exposure. Exits release cash and settle '
                        'their P&L before new entries at the same time. All net P&L is recorded in portfolio equity.')
    if partial_coverage:
        report_id += '-partial-coverage'
        execution_label += ' · partial coverage'
    sizing_basis = 'session-opening sizing equity' if args.cap_sizing_at_start else 'session-opening equity'
    colour_label = '' if config.colour_filter else ' · colour filter off'
    long_colour = 'green and ' if config.colour_filter else ''
    short_colour = 'red and ' if config.colour_filter else ''
    long_entry, short_entry = config.rsi_thresholds()
    long_exit, short_exit = config.rsi_thresholds(holding=True)
    entry_rsi = (f' Longs require {long_colour}RSI > {long_entry:g}. Shorts require {short_colour}RSI < {short_entry:g}.'
                 if config.rsi_filter else ' RSI is recorded for reference. The filter is disabled for entries and exits.')
    if not config.rsi_filter and config.colour_filter:
        entry_rsi += ' Longs require a green candle and shorts require a red candle.'
    exit_rsi = f' or RSI is ≤ {long_exit:g} for longs or ≥ {short_exit:g} for shorts' if config.rsi_filter else ''
    exit_colour = ' or the candle colour condition fails' if config.colour_filter else ''
    exit_gap = config.gap_pct if config.exit_gap_pct is None else config.exit_gap_pct
    report = dict(
        id=report_id, strategy_type='ema_sar_rsi', stock=market, stock_name=f'{market_name} portfolio', direction='both',
        strategy=(f'{market_name} portfolio · 2m EMA / SAR gap > {config.gap_pct:g}% / {rsi_label}'
                  f'{exit_label}{colour_label} · entries {entry_window} IST{execution_label}{rsi_variant_label}'),
        config=dict(asdict(config), max_daily_entries=args.max_daily_entries,
                    **({'stop_loss_pct': args.stop_loss_pct} if args.stop_loss_pct is not None else {}), **risk,
                    **({'cap_sizing_at_start': True} if args.cap_sizing_at_start else {})),
        start=tested[0], end=tested[-1], requested_start=str(args.start),
        requested_end=str(args.end), expected_sessions=len(tested), warmup_day=warmup[0],
        warmup_sessions=len(warmup), generated_at=generated.isoformat(), starting_capital=starting_capital,
        **capital_meta, outcome_basis='net_day_pnl', warnings=warnings, fee_sources=SOURCES,
        data_source=('Saved and locally archived Upstox one-minute data, verified against the NSE daily reference' if total_market else
                     'Frozen Upstox one-minute archive, checked against the common NSE session calendar'),
        corporate_action_source=basis['source'], membership_source=universe['source'],
        membership_as_of=universe['fetched_at'], max_drawdown_pct=portfolio_drawdown(trades, starting_capital),
        xirr_pct=xirr_pct(starting_capital, curve[-1]['equity'], tested),
        days=trades, skipped=[dict(date=day, reason='No portfolio trades') for day in tested if day not in trade_days],
        curve=curve, stock_results=stock_results,
        price_basis=(dict(source=basis['source'], bhavcopy_url_template=basis['bhavcopy_url_template'],
                          audited_nifty50=basis,
                          daily_reference_sha256=hashlib.sha256(args.total_market_reference.read_bytes()).hexdigest(),
                          nse_actions_sha256=hashlib.sha256(action_file.read_bytes()).hexdigest()) if total_market else basis),
        **({'market_coverage': coverage} if total_market else {}),
        **({'standalone_stock_results': standalone} if standalone else {}),
        **summarize(trades, curve, starting_capital), assumptions=[
            capital_rule,
            (f'All {len(items)} names come from the archived {market_name} roster. '
             'Membership is applied retrospectively across the full test.'),
            *([f"Verified {coverage['verified']:,} of {coverage['expected']:,} exchange-reported stock-sessions. "
               f"{coverage['eligible']:,} stock-sessions were eligible after indicator warmup. "
               'The Nifty 50 symbols use the original audited inputs. Other symbols exclude missing, incomplete and '
               'unreconciled stock-sessions and restart indicators after a missing exchange session or a documented '
               'capital action. Stock-specific intraday eligibility '
               'and circuit fill restrictions are outside the simulation.'] if total_market else []),
            'Two-minute candles start at each continuous session open. EMA 20, Wilder RSI 14 and SAR .02/.02/.20 '
            f'carry across sessions.{entry_rsi} '
            f'Both sides require a strict {config.gap_pct:g}% EMA-relative gap in the corresponding direction to enter.',
            *([f'For entries, the completed signal candle must have an absolute open-to-close distance of at least '
               f'{config.min_entry_body_pct:g}% of its open.'] if config.min_entry_body_pct else []),
            f'Enter at the next candle open {entry_window} IST. Exit at the next open when the directional '
            f'gap is at or below {exit_gap:g}%{exit_rsi}'
            f'{exit_colour}. '
            'Same-open reversals and later re-entry are allowed. Flatten at 15:15 IST. Sessions without that minute '
            'only contribute indicator candles.',
            'Use whole shares, historical cash-equity price scale for fills, and modeled Zerodha charges. '
            'Spread and additional slippage are set to zero. The price-basis audit records corporate-action handling.',
            'Drawdown uses portfolio realized equity after each exit time. The chart shows equity at each session close.',
            *([f'Take at most {args.max_daily_entries} filled entries per day across all stocks. Signals are processed in '
               'time order, with wider entry gaps ranked first at the same time and symbol order breaking exact ties. '
               'Each re-entry or reversal counts as a new entry.'] if capped else []),
            *(['Leverage is modeled at the stated multiple. Stock-specific margin changes and forced broker liquidation '
               'are outside the simulation.'] if config.leverage != 1 else []),
            *([f'A {args.stop_loss_pct:g}% price stop is active from entry. One-minute highs and lows detect touches. '
               'Fill at the stop price on a touch or the minute open on an adverse gap. Scheduled open exits take '
               'precedence at the same open. Cash from an intraminute stop becomes available after that minute’s open.']
              if args.stop_loss_pct is not None else []),
            *([f'Cap the planned loss at the stop, including modeled charges, at {args.trade_risk_pct:g}% '
               f'of {sizing_basis} per trade.'] if args.trade_risk_pct is not None else []),
            *([f'Use a daily risk budget of {args.daily_risk_pct:g}% of {sizing_basis}. Each realized net '
               'loss and the planned stop loss, including charges, of each open trade consume the budget. A close '
               'releases its planned risk, and profitable closes do not offset booked losses. Size new orders to '
               'fit the budget and skip any order for which one share does not fit. Opening gaps can exceed '
               'planned risk.'] if args.daily_risk_pct is not None else []),
        ],
    )
    output = OUTPUT/market/generated.strftime('%Y%m%dT%H%M%S.%fZ')
    output.mkdir(parents=True)
    write_csv(output/'stocks.csv', stock_results, list(stock_results[0]))
    write_csv(output/'trades.csv', trades, list(trades[0]) if trades else ['stock', 'date', 'direction', 'net_pnl'])
    if standalone:
        write_csv(output/'standalone-stocks.csv', standalone, list(standalone[0]))
    atomic_json(output/'report.json', report)
    atomic_json(ROOT/'dashboard'/'reports'/(report_id+'.json'), report)
    print(json.dumps({key: report[key] for key in ('start', 'end', 'trade_count', 'winning_trades',
          'starting_capital', 'final_capital', 'total_gross_pnl', 'total_charges', 'final_pnl',
          'return_pct', 'xirr_pct', 'max_drawdown_pct', 'profit_factor', 'sides')}, indent=2))
    print(output)


if __name__ == '__main__':
    main()
