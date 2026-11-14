"""Authenticated paper-only streaming controller, scoped to the signed-in user."""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Literal

import websocket
from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from core.market_data import upstox_stream
from core.portfolio.intraday_paper import (Engine, INTERVAL, ENTRY_WINDOW, MAX_QUOTE_AGE,
                                          CHART_START, SQUARE_OFF, SESSION_END)
from core.research import accounts, store, identity
from core.research.intraday_data import IST

router = APIRouter(prefix='/api/intraday-paper')
KEY = 'live/intraday_paper'
SCHEDULE_KEY = KEY + '/schedule'
FEED_START = '09:14'
LOCK = threading.RLock()
RUNNERS = {}
logger = logging.getLogger(__name__)


class Config(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    spread_stop: Literal['closed'] = 'closed'
    min_gap_pct: float = Field(.1, ge=0, le=10)
    stop_spread_pct: float = Field(.02, ge=0, le=100)
    target_pct: float = Field(.3, gt=0, le=20)
    entry_cutoff: str = Field(SQUARE_OFF, pattern=r'^\d{2}:\d{2}$')
    square_off: str = Field(SQUARE_OFF, pattern=r'^\d{2}:\d{2}$')

    @model_validator(mode='before')
    @classmethod
    def remove_legacy_fields(cls, value):
        if isinstance(value, dict):
            legacy = ('per_stock_capital', 'per_trade', 'stop_spread_points')
            return {key: setting for key, setting in value.items() if key not in legacy}
        return value

    @model_validator(mode='after')
    def times(self):
        # Normalize schedule fields from older saved settings and clients.
        self.entry_cutoff = self.square_off = SQUARE_OFF
        return self


def saved():
    data = store.read(KEY, dict(config={}, trades=[], paused=False))
    data['config'] = Config(**data['config']).model_dump()
    return data


@router.get('')
def state():
    with LOCK:
        runner = RUNNERS.get(identity.username())
        data = saved()
        if runner and runner['thread'].is_alive():
            # Both UIs read the same persisted trade ledger. Candle updates can be newer.
            data['stocks'] = runner['engine'].snapshot()['stocks']
        return dict(**data, running=bool(runner and runner['thread'].is_alive()),
                    scheduled=bool(store.read(SCHEDULE_KEY, False)),
                    message=runner['message'] if runner else 'Stopped. Start to connect to Upstox.',
                    heartbeat=runner.get('heartbeat') if runner else None,
                    feed=runner.get('feed', {}) if runner else {},
                    session_day=datetime.now(IST).date().isoformat(),
                    watchlist=[item['symbol'] for item in store.read('universes/nifty50', {}).get('instruments', [])],
                    token_saved=store.token_saved(),
                    fee_model='Estimated Upstox Plus intraday charges',
                    candle_source='Completed Upstox 1m history + sampled live ticks; fresh quote at entry ranking')


@router.put('/config')
def configure(value: Config):
    with LOCK:
        runner = RUNNERS.get(identity.username())
        data = saved()
        config = value.model_dump()
        active = runner and runner['thread'].is_alive()
        positions = runner['engine'].trades if active else data['trades']
        updated = Engine(data['config'], positions)
        updated.apply_config(config)
        data.update(config=config, trades=updated.trades)
        store.write(KEY, data)
        if active:
            runner['engine'].config = config
            runner['engine'].trades = updated.trades
    return state()


@router.get('/decisions')
def decisions(symbol: str = Query(min_length=1, max_length=32), day: date | None = None):
    session = (day or datetime.now(IST).date()).isoformat()
    with LOCK:
        runner = RUNNERS.get(identity.username())
        if runner and runner.get('decision_day') == session:
            records = runner['engine'].decisions.values()
        else:
            records = store.read(f'{KEY}/decisions/{session}', [])
        rows = [row for row in records if row['symbol'] == symbol.upper()]
    return dict(day=session, symbol=symbol.upper(), rows=sorted(rows, key=lambda row: row['entry_boundary'], reverse=True))


@router.get('/chart-history')
def chart_history(day: date, symbol: str = Query(min_length=1, max_length=32)):
    session = day.isoformat()
    with LOCK:
        stocks = store.read(f'{KEY}/charts/{session}', [])
        if session == datetime.now(IST).date().isoformat():
            runner = RUNNERS.get(identity.username())
            if runner and runner.get('decision_day') == session:
                latest = runner['engine'].snapshot()['stocks']
            else:
                latest = saved().get('stocks', [])
            stocks = merge_charts(stocks, latest, session)
        stock = next((stock for stock in stocks if stock['symbol'] == symbol.upper()), None)
    return dict(day=session, stock=stock)


@router.post('/pause')
def pause():
    with LOCK:
        data = saved()
        data['paused'] = not data.get('paused', False)
        runner = RUNNERS.get(identity.username())
        if runner:
            runner['engine'].paused = data['paused']
        store.write(KEY, data)
    return state()


@router.post('/stop')
def stop():
    with LOCK:
        store.write(SCHEDULE_KEY, False)
        runner = RUNNERS.get(identity.username())
        if runner:
            runner['stop'].set()
    return state()


@router.post('/start')
def start():
    with LOCK:
        store.token()
        clock = datetime.now(IST)
        if during_session(clock):
            start_runner()
        elif clock.strftime('%H:%M') >= SESSION_END:
            data = saved()
            if any(trade['status'] == 'open' for trade in data['trades']):
                engine = Engine(data['config'], data['trades'])
                engine.stocks = {stock['key']: dict(stock, current=None) for stock in data.get('stocks', [])}
                engine.square_off(int(clock.timestamp()*1000), overdue=True)
                data['trades'] = engine.trades
                store.write(KEY, data)
        store.write(SCHEDULE_KEY, True)
    return state()


def during_session(clock):
    return clock.weekday() < 5 and FEED_START <= clock.strftime('%H:%M') < SESSION_END


def start_runner():
    with LOCK:
        owner = identity.username()
        previous = RUNNERS.get(owner)
        if previous and previous['thread'].is_alive():
            return
        items = store.read('universes/nifty50', {}).get('instruments', [])
        if not items:
            raise ValueError('Refresh the Nifty 50 universe in Market data first.')
        if len(items) > 60 or any(not i.get('key', '').startswith('NSE_EQ|') for i in items):
            raise ValueError('Invalid Nifty 50 instrument snapshot. Refresh Market data.')
        store.token()
        data = saved()
        engine = Engine(data['config'], data['trades'])
        engine.paused = data.get('paused', False)
        runner = dict(engine=engine, stop=threading.Event(), message='Connecting to Upstox…', heartbeat=None)
        runner['thread'] = threading.Thread(target=run, args=(runner, items, identity.current()), daemon=True,
                                            name='intraday-paper')
        RUNNERS[owner] = runner
        runner['thread'].start()


def schedule():
    """Start enabled accounts at market open; each worker exits at the close."""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            if during_session(datetime.now(IST)):
                try:
                    users = [user for user in accounts.users() if user['enabled']] if accounts.enabled() else [None]
                    for user in users:
                        with identity.scope(user), LOCK:
                            if store.read(SCHEDULE_KEY, False):
                                try:
                                    start_runner()
                                except ValueError:
                                    logger.warning('Intraday paper could not start; check token and universe')
                except Exception:
                    logger.warning('Intraday paper scheduler could not start an enabled scanner')
            stop.wait(3)

    thread = threading.Thread(target=loop, name='intraday-paper-scheduler', daemon=True)
    thread.start()
    return stop, thread


def merge_charts(archived, latest, session):
    archive = {stock['symbol']: stock for stock in archived}
    for stock in latest:
        old = archive.get(stock['symbol'], {})
        bars = {bar['timestamp']: bar for bar in old.get('bars', [])}
        for bar in stock['bars']:
            if datetime.fromtimestamp(bar['timestamp']/1000, IST).date().isoformat() == session:
                previous = bars.get(bar['timestamp'], {})
                if bar.get('day_change_pct') is None and previous.get('day_change_pct') is not None:
                    bar = dict(bar, day_change_pct=previous['day_change_pct'])
                bars[bar['timestamp']] = bar
        if bars:
            archive[stock['symbol']] = dict(stock, bars=sorted(bars.values(), key=lambda bar: bar['timestamp']))
    return list(archive.values())


def checkpoint(runner):
    engine = runner['engine']
    snapshot = engine.snapshot()
    store.write(KEY, dict(config=engine.config, **snapshot))
    if runner.get('decision_day') and snapshot['stocks']:
        # Archive once per candle and at shutdown, preserving earlier bars through reconnects.
        boundary = int(datetime.now(IST).timestamp()*1000) // INTERVAL
        if runner.get('archive_boundary') != boundary or runner.get('archive_final'):
            session = runner['decision_day']
            key = f'{KEY}/charts/{session}'
            store.write(key, merge_charts(store.read(key, []), snapshot['stocks'], session))
            runner['archive_boundary'] = boundary
    if engine.decisions_dirty:
        store.write(f'{KEY}/decisions/{runner["decision_day"]}', list(engine.decisions.values()))
        engine.decisions_dirty = False
    runner['heartbeat'] = store.now()


def run(runner, items, user):
    with identity.scope(user):
        _run(runner, items)


def _run(runner, items):
    engine, socket, session, market_open = runner['engine'], None, None, False
    pending, next_refresh, last_save = {}, 0, 0
    next_audit = 0
    squared_off = False
    finished = False
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='intraday-warmup')
    try:
        while not runner['stop'].is_set():
            clock = datetime.now(IST)
            now = int(clock.timestamp() * 1000)
            if not during_session(clock):
                with LOCK:
                    if session == clock.date().isoformat() and clock.strftime('%H:%M') >= SESSION_END:
                        if not squared_off:
                            engine.square_off(now)
                        end_ms = int(clock.replace(hour=15, minute=30, second=0, microsecond=0).timestamp()*1000)
                        engine.finish_session(end_ms)
                    finished = True
                break
            try:
                if not squared_off and clock.strftime('%H:%M') >= SQUARE_OFF:
                    with LOCK:
                        engine.square_off(now)
                        checkpoint(runner)
                    squared_off = True
                today = clock.date().isoformat()
                if runner.get('decision_day') != today:
                    with LOCK:
                        if engine.decisions_dirty:
                            checkpoint(runner)
                        engine.decisions = {(row['symbol'], row['entry_boundary']): row
                                            for row in store.read(f'{KEY}/decisions/{today}', [])}
                        engine.rejected_quotes.clear()
                        runner['decision_day'] = today
                    first_boundary = int(clock.replace(hour=9, minute=18, second=0, microsecond=0).timestamp()*1000)
                    next_audit = max(first_boundary, now // INTERVAL * INTERVAL)
                if socket is None or session != today:
                    if socket:
                        socket.close()
                    socket = upstox_stream.connect([i['key'] for i in items])
                    session, market_open = clock.date().isoformat(), False
                    with LOCK:
                        engine.stocks.clear()
                        for item in items:
                            engine.seed(item, [], clock)
                    next_refresh = 0
                # Reconcile sampled candles with official completed minute OHLCV.
                # This repairs startup/reconnect gaps, without ever replaying fills.
                if CHART_START <= clock.strftime('%H:%M') < '15:28' and now >= next_refresh and not pending:
                    for item in items:
                        pending[pool.submit(upstox_stream.completed_minutes, item, session, clock)] = (item, session, clock)
                    next_refresh = now // INTERVAL * INTERVAL + INTERVAL + 10000
                if clock.strftime('%H:%M') >= '15:29':
                    for future in pending:
                        future.cancel()
                for future in list(pending):
                    if not future.done():
                        continue
                    item, requested_day, requested_clock = pending.pop(future)
                    if future.cancelled() or requested_day != session:
                        continue
                    try:
                        minutes = future.result()
                        seeded = Engine(engine.config)
                        seeded.seed(item, minutes, requested_clock)
                        history = seeded.stocks[item['key']]
                        with LOCK:
                            stock = engine.stocks[item['key']]
                            # Only install a complete prefix. Never overwrite newer live bars.
                            if history['ready']:
                                cutoff = int(requested_clock.timestamp() * 1000) // INTERVAL * INTERVAL
                                stock['bars'] = history['bars'] + [b for b in stock['bars'] if b['timestamp'] >= cutoff]
                                stock['ready'] = all(b.get('complete', True) for b in stock['bars'])
                                stock['message'] = 'Ready' if stock['ready'] else 'Repairing candle gap'
                    except Exception:
                        with LOCK:
                            engine.stocks[item['key']]['message'] = 'History unavailable; awaiting complete coverage'
                try:
                    raw = socket.recv()
                except websocket.WebSocketTimeoutException:
                    raw = None
                if raw is not None:
                    if not raw:
                        raise ValueError('Disconnected')
                    if isinstance(raw, bytes):
                        event = upstox_stream.decode(raw, require_book=False)
                        if event['market_status'] is not None:
                            market_open = event['market_status'] == 'NORMAL_OPEN'
                        with LOCK:
                            feed = runner.setdefault('feed', dict(messages=0, quote_updates=0))
                            feed.update(messages=feed['messages'] + 1,
                                        quote_updates=feed['quote_updates'] + len(event['quotes']),
                                        received_at=store.now())
                            if event['market_status'] is not None:
                                feed['market_status'] = event['market_status']
                            for quote in event['quotes']:
                                stock = engine.stocks.get(quote['key'])
                                if stock:
                                    stock.update(feed_price=quote['price'], feed_trade_time=quote['trade_timestamp'],
                                                 feed_received_at=now, indicative_price=quote.get('indicative_price'),
                                                 day_volume=quote.get('volume'))
                                    if quote.get('previous_close'):
                                        stock.setdefault('previous_close', quote['previous_close'])
                            before = [(t['id'], t['status']) for t in engine.trades]
                            if event['kind'] == 'initial_feed':
                                for quote in event['quotes']:
                                    if quote['key'] in engine.stocks:
                                        engine.stocks[quote['key']]['volume'] = quote.get('volume')
                            tick_clock = datetime.now(IST)
                            if not squared_off and tick_clock.strftime('%H:%M') >= SQUARE_OFF:
                                engine.square_off(int(tick_clock.timestamp()*1000))
                                squared_off = True
                                checkpoint(runner)
                            if (market_open and event['kind'] == 'live_feed' and during_session(tick_clock)
                                    and not runner['stop'].is_set()):
                                for quote in event['quotes']:
                                    engine.tick(quote, int(datetime.now(IST).timestamp() * 1000))
                            if before != [(t['id'], t['status']) for t in engine.trades]:
                                checkpoint(runner)
                with LOCK:
                    audit_now = int(datetime.now(IST).timestamp()*1000)
                    if market_open and not runner['stop'].is_set():
                        before_rank = len(engine.trades)
                        engine.rank_entries(audit_now)
                        if len(engine.trades) != before_rank:
                            checkpoint(runner)
                        while audit_now >= next_audit + ENTRY_WINDOW + MAX_QUOTE_AGE:
                            engine.expire_entry_window(next_audit, audit_now)
                            next_audit += INTERVAL
                    runner['message'] = 'Connected · scanning live data' if market_open else 'Connected · waiting for NSE NORMAL_OPEN status'
                    if time.monotonic() - last_save > 5:
                        checkpoint(runner)
                        last_save = time.monotonic()
            except Exception:
                with LOCK:
                    runner['message'] = 'Feed unavailable. Entries blocked; retrying. Check Upstox token and market-data permissions.'
                    engine.discard_candidates()
                    for stock in engine.stocks.values():
                        stock['ready'] = False
                    checkpoint(runner)
                if socket:
                    try:
                        socket.close()
                    except Exception:
                        pass
                socket = None
                runner['stop'].wait(5)
    finally:
        if socket:
            socket.close()
        pool.shutdown(wait=True, cancel_futures=True)
        with LOCK:
            engine.discard_candidates()
            runner['archive_final'] = True
            checkpoint(runner)
            runner['message'] = 'Session ended. Chart and trades saved.' if finished else 'Stopped. Saved positions remain; exit monitoring resumes when started.'


def shutdown():
    for runner in list(RUNNERS.values()):
        runner['stop'].set()
    for runner in list(RUNNERS.values()):
        runner['thread'].join(timeout=3)
