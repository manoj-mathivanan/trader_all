"""Fill missing one-minute sessions for the database's Nifty Total Market snapshot."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import gzip
import json
from pathlib import Path
import sys
from time import monotonic, sleep
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from core.research import intraday_data, options_history, postgres_store as pg, store
from scripts.pull_nifty_minute_history import expected_calendar


REVIEWED_END = date(2026, 11, 8)
# NSE/CMTR/76941 schedules the Sunday Muhurat session on November 8.
NOVEMBER_SESSIONS = ('2026-11-04', '2026-11-05', '2026-11-06', '2026-11-08')
REQUEST_SPACING = 1.1  # Upstox permits 2,000 standard API calls per 30 minutes.


def trading_days(start, end):
    if start > end or end > REVIEWED_END or end >= datetime.now(intraday_data.IST).date():
        raise ValueError('Use a valid date range ending by November 8, 2026, after the sessions close.')
    days = expected_calendar(start, min(end, date(2026, 11, 3)))
    return days + [day for day in NOVEMBER_SESSIONS if str(start) <= day <= str(end)]


def request_windows(days):
    """Group missing dates into requests spanning at most 28 calendar days."""
    while days:
        limit = str(date.fromisoformat(days[0]) + timedelta(days=27))
        count = sum(day <= limit for day in days)
        yield days[:count]
        days = days[count:]


def coverage(items, days):
    rows = pg.connection().execute(
        'SELECT isin,session,candle_count FROM trader.intraday_sessions '
        'WHERE namespace=%s AND interval_minutes=1 AND isin=ANY(%s) '
        'AND session=ANY(%s) AND candle_count>0',
        (pg.namespace(), [item['isin'] for item in items], days),
    )
    return {(isin, day): count for isin, day, count in rows}


def fetch_window(client, token, item, days):
    key = quote(item['key'], safe='')
    path = f'/v3/historical-candle/{key}/minutes/1/{days[-1]}/{days[0]}'
    candles = options_history.request(client, token, path)['data']['candles']
    grouped = defaultdict(list)
    wanted = set(days)
    for row in candles:
        instant = datetime.fromisoformat(row[0])
        if instant.tzinfo is None:
            raise ValueError('Provider candle has no timezone.')
        day = str(instant.astimezone(intraday_data.IST).date())
        if not days[0] <= day <= days[-1]:
            raise ValueError('Provider returned a candle outside the requested dates.')
        if day in wanted:
            grouped[day].append(row)

    records, invalid = {}, {}
    for day, raw in grouped.items():
        try:
            records[day] = intraday_data.normalize(raw, day, 1)
        except (ValueError, TypeError, OverflowError) as exc:
            invalid[day] = str(exc)
    return records, invalid


def save_window(client, token, item, days):
    records, invalid = fetch_window(client, token, item, days)
    if not records:
        return 0, 0, invalid
    isin = item['isin']

    written = candle_count = 0
    fetched_at = store.now()
    with pg.transaction():
        # Check again under the same lock used by other application writers.
        already_saved = coverage([item], list(records))
        for day, bars in records.items():
            if (isin, day) in already_saved:
                continue
            store.write(intraday_data.cache_key(isin, day, 1), dict(
                instrument=item, interval_minutes=1, source='Upstox historical V3',
                fetched_at=fetched_at, bars=bars,
            ))
            written += 1
            candle_count += len(bars)
    return written, candle_count, invalid


def archive_path(root, item, days):
    return root/item['isin']/f'{days[0]}_{days[-1]}.json.gz'


def save_archive_window(client, token, item, days, root):
    records, invalid = fetch_window(client, token, item, days)
    path = archive_path(root, item, days)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix('.part')
    try:
        with gzip.open(partial, 'wt', encoding='utf-8', compresslevel=3) as file:
            json.dump(dict(isin=item['isin'], requested_days=days, sessions=records, invalid=invalid),
                      file, separators=(',', ':'), allow_nan=False)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return len(records), sum(map(len, records.values())), invalid


def summarize(items, days, saved):
    counts = Counter(isin for isin, _ in saved)
    no_data = [item['symbol'] for item in items if not counts[item['isin']]]
    print(f'Coverage in window: {len(counts)}/{len(items)} stocks with candles, '
          f'{len(saved)}/{len(items) * len(days)} stock-sessions, {sum(saved.values()):,} candles.')
    print(f'Stocks with candles on every requested date: {sum(n == len(days) for n in counts.values())}.')
    special = {*intraday_data.SPECIAL_SESSIONS, '2026-11-08'}
    short = sum(count < 375 for (_, day), count in saved.items() if day not in special)
    print(f'Stored regular-date sessions with fewer than 375 candles: {short}.')
    if no_data:
        print(f'Stocks with zero candles in window: {", ".join(no_data)}')


def run(start, end, symbols, audit_only, listed_reference=None, archive=None):
    if not store.database_enabled():
        raise ValueError('This backfill requires the shared PostgreSQL database.')
    days = trading_days(start, end)
    if not days:
        raise ValueError('The range contains no reviewed trading sessions.')
    snapshot = store.read('universes/niftytotalmarket')
    if not snapshot or not snapshot.get('instruments'):
        raise ValueError('No saved Nifty Total Market snapshot.')
    items = snapshot['instruments']
    if symbols:
        unknown = symbols - {item['symbol'] for item in items}
        if unknown:
            raise ValueError(f'Unknown snapshot symbols: {", ".join(sorted(unknown))}')
        items = [item for item in items if item['symbol'] in symbols]
    print(f'{len(items)} tradable stocks from snapshot {snapshot["fetched_at"]} in {pg.namespace()}. '
          f'Window {start} through {end}, {len(days)} trading sessions.')

    listed = None
    if listed_reference is not None:
        with gzip.open(listed_reference, 'rt', encoding='utf-8') as file:
            reference = json.load(file)
        if not set(days) <= reference['sources'].keys():
            raise ValueError('The exchange reference does not cover every requested date.')
        listed = reference['symbols']

    if audit_only:
        summarize(items, days, coverage(items, days))
        return 0

    with pg.mutex('nifty-total-market-minute-backfill', timeout=0):
        saved = coverage(items, days)
        plan = [(item, window) for item in items for window in request_windows([
            day for day in days if (item['isin'], day) not in saved
            and (listed is None or day in listed.get(item['symbol'], {}))
        ])]
        if archive is not None:
            plan = [(item, days) for item, days in plan if not archive_path(archive, item, days).exists()]
        plan.sort(key=lambda task: task[1][-1], reverse=True)
        print(f'{len(saved)} existing stock-sessions; {len(plan)} Upstox requests planned.')
        started = monotonic()
        next_request = started
        written = candles = failures = invalid_count = 0
        token = store.token() if plan else None
        with httpx.Client(timeout=30) as client:
            for number, (item, window) in enumerate(plan, 1):
                sleep(max(0, next_request - monotonic()))
                next_request = monotonic() + REQUEST_SPACING
                try:
                    sessions, bars, invalid = (save_window(client, token, item, window) if archive is None else
                                               save_archive_window(client, token, item, window, archive))
                except options_history.ProviderError as exc:
                    if any(f'HTTP {code}' in str(exc) for code in (401, 403, 429)):
                        raise
                    failures += 1
                    print(f'{item["symbol"]} {window[0]} to {window[-1]}: {exc}')
                else:
                    written += sessions
                    candles += bars
                    invalid_count += len(invalid)
                    for day, reason in sorted(invalid.items()):
                        print(f'{item["symbol"]} {day}: {reason}')
                if number % 25 == 0 or number == len(plan):
                    elapsed = monotonic() - started
                    remaining = elapsed / number * (len(plan) - number)
                    print(f'{number}/{len(plan)} requests processed; {written:,} sessions and '
                          f'{candles:,} candles added; ETA {remaining / 60:.1f} minutes.')

        if archive is None:
            summarize(items, days, coverage(items, days))
        print(f'Run finished in {(monotonic() - started) / 60:.1f} minutes; '
              f'{failures} failed requests, {invalid_count} invalid sessions.')
        return 2 if failures or invalid_count else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True)
    parser.add_argument('--symbol', action='append', default=[], help='Limit to a symbol. Repeat for multiple stocks.')
    parser.add_argument('--audit-only', action='store_true', help='Read coverage without fetching or writing.')
    parser.add_argument('--listed-reference', type=Path, help='Fetch only stock-sessions present in the NSE daily reference.')
    parser.add_argument('--archive', type=Path, help='Save fetched windows locally instead of writing to PostgreSQL.')
    args = parser.parse_args()
    try:
        sys.exit(run(args.start, args.end, set(args.symbol), args.audit_only, args.listed_reference, args.archive))
    except ValueError as exc:
        sys.exit(str(exc))
