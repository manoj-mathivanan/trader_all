"""Server-side, candle-observed paper sessions. No broker order client is used."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import logging
from functools import lru_cache
from threading import Event, Thread
from urllib.parse import quote

import httpx

from core.research import accounts, identity, intraday2_data, intraday2_runner, store, upstox
from core.research.intraday_data import IST, cache_key, normalize

ROOT = 'live/intraday2/paper'
MARKET = 'intraday2_market'
logger = logging.getLogger(__name__)


def key(preset):
    return f'{ROOT}/{preset}'


def history(preset, offset):
    base = key(preset)
    days = store.read(base + '/days', [])
    return dict(runs=[store.read(f'{base}/sessions/{day}') for day in days[offset:offset + 20]],
                total=len(days))


def state(preset):
    base = key(preset)
    data = store.read(base, {'enabled': False})
    day = datetime.now(IST).date().isoformat()
    return dict(data, day=day, session=store.read(f'{base}/sessions/{day}'),
                tokenSaved=store.token_saved())


def enable(preset, settings, items):
    store.token()
    base = key(preset)
    clock = datetime.now(IST).isoformat()
    with store.LOCK:
        schedule = store.read(base, {})
        if not schedule.get('enabled'):
            today = clock[:10]
            if store.read(f'{base}/sessions/{today}'):
                raise ValueError('A paper session already exists today. Enable again on the next trading day.')
            store.write(base, dict(enabled=True, enabledAt=clock, config=dict(settings, stocks=list(items)),
                                   items=items))
    return state(preset)


def disable(preset):
    base = key(preset)
    with store.LOCK:
        schedule = store.read(base)
        if schedule and schedule['enabled']:
            store.write(base, dict(schedule, enabled=False, disabledAt=datetime.now(IST).isoformat()))
    return state(preset)


def fetch_current(item, clock, token):
    day = clock.date().isoformat()
    minute = clock.strftime('%H:%M')
    name = f"{MARKET}/{item['isin']}/{day}"
    previous = store.read(name, [])
    if len(previous) == 375:
        return previous
    url = f"https://api.upstox.com/v3/historical-candle/intraday/{quote(item['key'], safe='')}/minutes/1"
    try:
        with httpx.Client(timeout=8) as client:
            payload = upstox.get(client, url, headers={'Authorization': 'Bearer ' + token,
                                                      'Accept': 'application/json'}).json()
        if payload.get('status') != 'success':
            return previous
        raw = [row for row in payload['data']['candles']
               if datetime.fromisoformat(row[0]).astimezone(IST).date() == clock.date()]
        bars = {bar['time']: bar for bar in normalize(raw, day, 1) if '09:15' <= bar['time'] < min(minute, '15:30')}
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        logger.warning('Intraday2 paper market candles are unavailable for %s', item['symbol'])
        return previous
    appended = list(previous)
    for index in range(555 + len(previous), 930):
        stamp = f'{index // 60:02d}:{index % 60:02d}'
        if stamp not in bars:
            break
        appended.append(bars[stamp])
    if len(appended) > len(previous):
        with store.LOCK:
            store.write(name, appended)
            if len(appended) == 375:
                historical = cache_key(item['isin'], day, 1)
                if not store.exists(historical):
                    store.write(historical, dict(instrument=item, interval_minutes=1, bars=appended,
                                                  source='Upstox intraday V3', fetched_at=store.now()))
    return appended


@lru_cache(maxsize=100)
def warmup(isin, symbol, day):
    # Freeze each symbol's pre-session warm-up once so late DB revisions cannot move paper fills.
    name = f"run_intraday/intraday2-paper/{isin}/{day}"
    saved = store.read(name)
    if saved is not None:
        return saved
    session = datetime.fromisoformat(day).date()
    rows = intraday2_data.sessions(isin, (session - timedelta(days=45)).isoformat(),
                                   (session - timedelta(days=1)).isoformat())[-12:]
    bars = [bar for _, values in rows for bar in values if '09:15' <= bar['time'] < '15:30']
    if not bars:
        raise ValueError(f"Missing PostgreSQL warm-up candles for {symbol}.")
    with store.LOCK:
        saved = store.read(name)
        if saved is None:
            store.write(name, bars)
            return bars
        return saved


def minute_at(when, day):
    stamp = datetime.fromisoformat(when).astimezone(IST)
    if stamp.date().isoformat() != day:
        return 555
    return stamp.hour * 60 + stamp.minute + bool(stamp.second or stamp.microsecond)


def tick(preset, schedule, clock, token, market):
    base = key(preset)
    day = clock.date().isoformat()
    session_name = f'{base}/sessions/{day}'
    old = store.read(session_name)
    if not schedule['enabled'] and (not old or old['status'] == 'complete'):
        return
    items = schedule['items']
    stocks = schedule['config']['stocks']
    missing = [(symbol, items[symbol]) for symbol in stocks if items[symbol]['isin'] not in market]
    if missing:
        with ThreadPoolExecutor(max_workers=4) as pool:
            bars = pool.map(lambda item: fetch_current(item, clock, token), (item for _, item in missing))
            for (_, item), values in zip(missing, bars):
                market[item['isin']] = values
    current = {symbol: market[items[symbol]['isin']] for symbol in stocks}
    count = min(map(len, current.values()))
    if not count or old and (old['status'] == 'complete' or count <= old['candleCount']):
        return
    interval = schedule['config']['timeframeMins']
    if interval > 1 and count % interval not in (0, 1):
        count -= (count - 1) % interval
        if old and count <= old['candleCount']:
            return
    # A restart can replay recorded fills and exits. A new entry requires an
    # open that was observed promptly rather than one backfilled after a gap.
    entry_minutes = list(old['config'].get('paperEntryMinutes', [])) if old else []
    opened = 555 + (count - 1) // interval * interval
    current_minute = clock.hour * 60 + clock.minute
    if opened < 915 and 1 <= current_minute - opened <= 2 and opened not in entry_minutes:
        entry_minutes.append(opened)
    config = dict(schedule['config'], preset=preset, fromDate=day, toDate=day, paper=True,
                  paperEntryMinutes=entry_minutes, paperStart=minute_at(schedule['enabledAt'], day),
                  paperStop=minute_at(schedule['disabledAt'], day) if not schedule['enabled'] else 915)
    result = intraday2_runner.invoke(config, (
        (symbol, warmup(items[symbol]['isin'], symbol, day) + current[symbol][:count]) for symbol in stocks))
    complete = count >= 361 and not result['positions']
    record = dict(result, day=day, candleCount=count, updatedAt=store.now(),
                  status='complete' if complete else 'running')
    with store.LOCK:
        latest = store.read(base)
        if latest != schedule:
            return
        store.write(session_name, record)
        if not old:
            store.write(base + '/days', [day, *store.read(base + '/days', [])])


def statuses(presets, clock, market, stop):
    users = [user for user in accounts.users() if user['enabled']] if accounts.enabled() else [None]
    for user in users:
        with identity.scope(user):
            for preset in presets:
                if stop.is_set():
                    return
                saved = store.read(key(preset))
                if not saved:
                    continue
                today = clock.date().isoformat()
                latest = store.read(key(preset) + '/days', [])[:1]
                if latest and latest[0] < today:
                    previous = key(preset) + '/sessions/' + latest[0]
                    old = store.read(previous)
                    if old['status'] == 'running':
                        store.write(previous, dict(old, status='incomplete'))
                if not ('09:16' <= clock.strftime('%H:%M') <= '15:35' and clock.weekday() < 5):
                    continue
                current = store.read(f'{key(preset)}/sessions/{today}') or {}
                if not saved['enabled'] and (not current or current['status'] == 'complete'):
                    continue
                try:
                    token = store.token()
                    tick(preset, saved, clock, token, market)
                except Exception:
                    logger.exception('Intraday2 paper session could not update')


def schedule(presets):
    stop = Event()

    def loop():
        last_minute = None
        while not stop.is_set():
            clock = datetime.now(IST)
            minute = clock.replace(second=0, microsecond=0)
            if minute != last_minute:
                last_minute = minute
                try:
                    statuses(presets, clock, {}, stop)
                except Exception:
                    logger.exception('Intraday2 paper scheduler could not update')
            stop.wait(5)

    thread = Thread(target=loop, name='intraday2-paper-scheduler', daemon=True)
    thread.start()
    return stop, thread
