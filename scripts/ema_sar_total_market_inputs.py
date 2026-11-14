"""Reconcile Nifty Total Market minute inputs against the NSE cash-market archive."""
from collections import Counter
from fractions import Fraction
import gzip
import hashlib
from itertools import chain
import json
from math import isclose
from statistics import median

from core.research import postgres_store as pg
from core.research.intraday_ema_sar import planned_trades
from scripts.backfill_nifty50_stock_minutes import valid_session


def price_factor(bars, reference):
    """Restore raw fill units using independently observed prices from the same session."""
    observed = (max(bar['high'] for bar in bars), min(bar['low'] for bar in bars), bars[-1]['close'])
    official = reference[4:7]  # NSE high, low and last traded price.

    def matches(factor):
        return all(isclose(p * factor, raw, rel_tol=.0005, abs_tol=.06)
                   for p, raw in zip(observed, official))

    if matches(1):
        return 1.
    ratio = median(raw / p for p, raw in zip(observed, official))
    factor = float(Fraction(ratio).limit_denominator(200))
    return factor if matches(factor) else None


def contiguous_blocks(dates, sessions, warmup, actions):
    block = []
    for day in dates:
        if day not in sessions or day in actions:
            if len(block) > warmup:
                yield block
            block = []
        if day in sessions:
            block.append(day)
    if len(block) > warmup:
        yield block


def database_records(isin, first, end):
    rows = pg.connection().execute(
        'SELECT s.session, c.content, d.sha256 FROM trader.intraday_sessions s '
        'JOIN trader.documents d ON d.namespace=s.namespace AND d.name=s.document_name '
        'JOIN trader.contents c ON c.sha256=d.sha256 '
        'WHERE s.namespace=%s AND s.isin=%s AND s.interval_minutes=1 '
        'AND s.session BETWEEN %s AND %s AND s.source_sha256=d.sha256 ORDER BY s.session',
        (pg.namespace(), isin, first, end)).fetchall()
    for day, content, checksum in rows:
        yield day, json.loads(pg.unpack(content, checksum)), checksum


def archive_records(item, paths):
    for path in paths:
        raw = path.read_bytes()
        checksum = hashlib.sha256(raw).hexdigest()
        window = json.loads(gzip.decompress(raw))
        if window['isin'] != item['isin'] or not window['sessions'].keys() <= set(window['requested_days']):
            raise ValueError(f'Invalid minute archive: {path}')
        for day, bars in sorted(window['sessions'].items()):
            yield day, dict(bars=bars), checksum


def backtest_total_market_stock(job):
    item, reference, actions, first, start, end, config, stop_loss_pct, archive_files = job
    symbol = item['symbol']
    stock = dict(stock=symbol, stock_name=item['name'], starting_capital=config.capital)
    expected = [day for day in sorted(reference) if first <= day <= end]
    coverage = Counter(expected=sum(day >= start for day in expected))
    digest = hashlib.sha256()
    if not expected:
        return dict(stock, input_sha256=digest.hexdigest(), coverage=dict(coverage)), [], None

    sessions, factors = {}, {}
    seen = set()
    for day, record, checksum in chain(database_records(item['isin'], first, end), archive_records(item, archive_files)):
        if day not in reference or not first <= day <= end or day in seen:
            continue
        seen.add(day)
        digest.update((day + checksum).encode('ascii'))
        if not valid_session(day, record, item['isin']):
            if day >= start:
                coverage['incomplete'] += 1
            continue
        factor = price_factor(record['bars'], reference[day])
        if factor is None:
            if day >= start:
                coverage['unreconciled_prices'] += 1
            continue
        sessions[day], factors[day] = record['bars'], factor

    coverage['verified'] = sum(day >= start for day in sessions)
    coverage['missing'] = coverage['expected'] - coverage['verified'] - coverage['incomplete'] - coverage['unreconciled_prices']
    plans = []
    # Restart indicators after a missing exchange session or a documented capital action.
    # Use the same eight exchange sessions of warmup as the fixed Nifty 50 comparison.
    warmup = sum(day < start for day in expected)
    warmup = max(warmup, 8)
    for block in contiguous_blocks(expected, sessions, warmup, actions):
        tested = [day for day in block[warmup:] if day >= start]
        if not tested:
            continue
        coverage['eligible'] += len(tested)
        plans.extend(dict(stock=symbol, **plan) for plan in planned_trades(
            {day: sessions[day] for day in block}, tested, config,
            fill_factor=factors.__getitem__, stop_loss_pct=stop_loss_pct))
    return dict(stock, input_sha256=digest.hexdigest(), coverage=dict(coverage)), plans, None
