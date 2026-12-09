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
OPEN = '09:15'
SQUARE_OFF = '15:15'
AFTER_SQUARE_OFF = '15:16'
MARKET_CLOSE = '15:30'
OPEN_MINUTE = 555
SQUARE_OFF_MINUTE = 915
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
                tokenSaved=store.token_saved(),preflight=store.read(f'live/intraday2/preflight/{day}'))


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


def provider_candles(client, item, token):
    url = f"https://api.upstox.com/v3/historical-candle/intraday/{quote(item['key'], safe='')}/minutes/1"
    payload = upstox.get(client, url, headers={'Authorization': 'Bearer ' + token,
                                              'Accept': 'application/json'}).json()
    if payload.get('status') != 'success' or not isinstance(payload.get('data', {}).get('candles'), list):
        raise ValueError('Upstox returned an invalid intraday candle response.')
    return payload['data']['candles']


def check_market_data(item):
    with httpx.Client(timeout=5) as client:
        candles = provider_candles(client, item, store.token())
    return dict(symbol=item['symbol'], candles=len(candles), checkedAt=store.now())


def fetch_current(item, clock, token, client):
    day = clock.date().isoformat()
    minute = clock.strftime('%H:%M')
    name = f"{MARKET}/{item['isin']}/{day}"
    previous = store.read(name, [])
    if len(previous) == 375:
        return previous
    try:
        raw = [row for row in provider_candles(client, item, token)
               if datetime.fromisoformat(row[0]).astimezone(IST).date() == clock.date()]
        bars = {bar['time']: bar for bar in normalize(raw, day, 1) if OPEN <= bar['time'] < MARKET_CLOSE}
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as exc:
        logger.warning('Intraday2 candles unavailable for %s: %s', item['symbol'], exc)
        return previous
    appended = list(previous)
    for index in range(OPEN_MINUTE + len(previous), 930):
        stamp = f'{index // 60:02d}:{index % 60:02d}'
        if stamp >= minute or stamp not in bars:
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
    if minute == SQUARE_OFF and len(appended) == SQUARE_OFF_MINUTE - OPEN_MINUTE and SQUARE_OFF in bars:
        # The opening price is observable before this minute's OHLCV is final.
        # Give the simulator that price for exits only and persist completed candles above.
        bar = bars[SQUARE_OFF]
        return [*appended, dict(bar, high=bar['open'], low=bar['open'], close=bar['open'], volume=0)]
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
    bars = [bar for _, values in rows for bar in values if OPEN <= bar['time'] < MARKET_CLOSE]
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
        return OPEN_MINUTE
    return stamp.hour * 60 + stamp.minute + bool(stamp.second or stamp.microsecond)


def tick(preset, schedule, clock, token, market, client):
    base = key(preset)
    day = clock.date().isoformat()
    session_name = f'{base}/sessions/{day}'
    old = store.read(session_name)
    complete = old and old['status'] == 'complete'
    minute = clock.strftime('%H:%M')
    archive_candles = minute == AFTER_SQUARE_OFF or minute >= MARKET_CLOSE
    if (complete and not archive_candles) or (not schedule['enabled'] and not old):
        return
    items = schedule['items']
    # An in-progress session owns its strategy settings. Schedule migrations
    # apply to subsequent sessions unless an empty session is explicitly reset.
    session_settings = old.get('config', schedule['config']) if old else schedule['config']
    stocks = session_settings['stocks']
    missing = [(symbol, items[symbol]) for symbol in stocks if items[symbol]['isin'] not in market]
    if missing:
        with ThreadPoolExecutor(max_workers=4) as pool:
            bars = pool.map(lambda item: fetch_current(item, clock, token, client), (item for _, item in missing))
            for (_, item), values in zip(missing, bars):
                market[item['isin']] = values
    if complete:
        return
    current = {symbol: market[items[symbol]['isin']] for symbol in stocks}
    count = min(map(len, current.values()))
    if not count or old and count <= old['candleCount']:
        return
    interval = session_settings['timeframeMins']
    if interval > 1 and count % interval not in (0, 1):
        count -= (count - 1) % interval
        if old and count <= old['candleCount']:
            return
    # A restart can replay recorded fills and exits. A new entry requires an
    # open that was observed promptly rather than one backfilled after a gap.
    entry_minutes = list(old['config'].get('paperEntryMinutes', [])) if old else []
    opened = OPEN_MINUTE + (count - 1) // interval * interval
    current_minute = clock.hour * 60 + clock.minute
    if opened < SQUARE_OFF_MINUTE and 1 <= current_minute - opened <= 2 and opened not in entry_minutes:
        entry_minutes.append(opened)
    config = dict(session_settings, preset=preset, fromDate=day, toDate=day, paper=True,
                  paperEntryMinutes=entry_minutes, paperStart=session_settings.get('paperStart', minute_at(schedule['enabledAt'], day)),
                  paperStop=minute_at(schedule['disabledAt'], day) if not schedule['enabled'] else SQUARE_OFF_MINUTE)
    if session_settings.get('paperQuoteExits'):
        config['paperObservedExits'] = old.get('observedExits', []) if old else []
    result = intraday2_runner.invoke(config, (
        (symbol, warmup(items[symbol]['isin'], symbol, day) + current[symbol][:count]) for symbol in stocks))
    complete = count > SQUARE_OFF_MINUTE - OPEN_MINUTE and not result['positions']
    record = dict(result, day=day, candleCount=count, updatedAt=store.now(),
                  instruments={symbol: item['isin'] for symbol, item in items.items()},
                  status='complete' if complete else 'running')
    with store.LOCK:
        latest = store.read(base)
        if latest != schedule:
            return
        if session_settings.get('paperQuoteExits'):
            from core.portfolio.orb_quote_paper import merge_observed
            record = merge_observed(record, store.read(session_name))
            record['config'].pop('paperObservedExits', None)
            record['status'] = 'complete' if count > SQUARE_OFF_MINUTE - OPEN_MINUTE and not record['positions'] else 'running'
        store.write(session_name, record)
        if not old:
            store.write(base + '/days', [day, *store.read(base + '/days', [])])


def saved_presets():
    # Enumerate only this account's schedule documents, excluding sessions/history.
    prefix = identity.private_name(ROOT + '/')
    return [name[len(prefix):] for name in store.keys(prefix)
            if name.startswith(prefix) and '/' not in name[len(prefix):]]


def preflight(presets, clock, client):
    """Prepare data before selection; never creates a session, basket or trade."""
    if clock.weekday() >= 5 or not '09:00' <= clock.strftime('%H:%M') < '09:14':
        return
    from core.portfolio import open_volatile_paper
    users = [u for u in accounts.users() if u['enabled']] if accounts.enabled() else [None]
    for user in users:
        with identity.scope(user):
            items = {}
            for preset in dict.fromkeys([*presets, *saved_presets()]):
                saved = store.read(key(preset), {})
                if saved.get('enabled'):
                    items.update({s:saved['items'][s] for s in saved['config']['stocks']})
            if not items: continue
            name = f'live/intraday2/preflight/{clock.date().isoformat()}'
            previous = store.read(name, {})
            record = dict(previous,checkedAt=store.now(),expectedStocks=len(items),status='preparing')
            try:
                token = store.token()
                observations = open_volatile_paper.quotes(client, items, token)
                # Warm the process cache, including after a server restart. The
                # persisted prior-session candles are frozen by warmup().
                for symbol,item in items.items():
                    warmup(item['isin'],symbol,clock.date().isoformat())
                record.update(status='prepared',quoteStocks=len(observations),historyStocks=len(items),
                              freshQuotes=sum(open_volatile_paper.usable(q,clock,True) for q in observations.values()))
                if len(observations) != len(items): record['status']='incomplete quotes'
                record.pop('error',None)
            except Exception as exc:
                record.update(status='failed',error=str(exc))
                logger.exception('Intraday2 pre-market preparation failed')
            store.write(name,record)


def statuses(presets, clock, market, stop, client):
    users = [user for user in accounts.users() if user['enabled']] if accounts.enabled() else [None]
    for user in users:
        with identity.scope(user):
            for preset in dict.fromkeys([*presets, *saved_presets()]):
                if stop.is_set():
                    return
                saved = store.read(key(preset))
                if not saved:
                    continue
                if saved.get('config', {}).get('strategy') == 'open_volatile':
                    continue  # Independent sub-minute quote loop, never candle replay.
                today = clock.date().isoformat()
                latest = store.read(key(preset) + '/days', [])[:1]
                if latest and latest[0] < today:
                    previous = key(preset) + '/sessions/' + latest[0]
                    old = store.read(previous)
                    if old['status'] == 'running':
                        store.write(previous, dict(old, status='incomplete'))
                if not (OPEN <= clock.strftime('%H:%M') <= '15:35' and clock.weekday() < 5):
                    continue
                current = store.read(f'{key(preset)}/sessions/{today}') or {}
                if not saved['enabled'] and not current:
                    continue
                try:
                    token = store.token()
                    tick(preset, saved, clock, token, market, client)
                except Exception:
                    logger.exception('Intraday2 paper session could not update')


def schedule(presets):
    stop = Event()

    def quote_loop():
        from core.portfolio import open_volatile_paper as volatile
        from core.portfolio import orb_quote_paper
        while not stop.is_set():
            try:
                clock = datetime.now(IST)
                if clock.weekday() < 5 and '09:14:00' <= clock.strftime('%H:%M:%S') <= '15:35:00':
                    users = [u for u in accounts.users() if u['enabled']] if accounts.enabled() else [None]
                    for user in users:
                        with identity.scope(user):
                            quote_cache = {}
                            for preset in dict.fromkeys([*presets, *saved_presets()]):
                                saved = store.read(key(preset))
                                if not saved: continue
                                is_volatile = saved['config'].get('strategy') == 'open_volatile'
                                if not is_volatile and not saved['config'].get('paperQuoteExits'): continue
                                latest = store.read(key(preset) + '/days', [])[:1]
                                if latest and latest[0] < clock.date().isoformat():
                                    previous_name = f'{key(preset)}/sessions/{latest[0]}'
                                    previous = store.read(previous_name)
                                    if previous and previous['status'] == 'running':
                                        store.write(previous_name, dict(previous, status='incomplete'))
                                old = store.read(f"{key(preset)}/sessions/{clock.date().isoformat()}")
                                if not saved['enabled'] and not old: continue
                                if old and old['status'] == 'complete': continue
                                if not old and clock.strftime('%H:%M') > saved['config']['entryEnd']: continue
                                try:
                                    with httpx.Client(timeout=2) as client:
                                        if is_volatile:
                                            volatile.tick(preset, saved, datetime.now(IST), store.token(), client, quote_cache=quote_cache)
                                        else:
                                            orb_quote_paper.tick(preset, saved, datetime.now(IST), store.token(), client)
                                except Exception:
                                    logger.exception('Open Volatile paper quote session could not update')
            except Exception:
                logger.exception('Open Volatile quote scheduler could not update')
            stop.wait(.25)

    def loop():
        last_poll = None
        while not stop.is_set():
            clock = datetime.now(IST)
            minute = clock.replace(second=0, microsecond=0)
            poll = (minute, clock.strftime('%H:%M') == SQUARE_OFF and clock.second >= 30)
            if poll != last_poll:
                last_poll = poll
                try:
                    with httpx.Client(timeout=5, limits=httpx.Limits(max_connections=8)) as client:
                        preflight(presets, clock, client)
                        statuses(presets, clock, {}, stop, client)
                except Exception:
                    logger.exception('Intraday2 paper scheduler could not update')
            stop.wait(5)

    thread = Thread(target=loop, name='intraday2-paper-scheduler', daemon=True)
    Thread(target=quote_loop, name='intraday2-open-volatile-quotes', daemon=True).start()
    thread.start()
    return stop, thread
