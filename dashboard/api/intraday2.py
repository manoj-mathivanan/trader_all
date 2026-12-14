"""Authenticated Intraday2 backtests and paper trading."""
import csv
from datetime import date, datetime
import io
import json
import logging
import re
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.research import identity, intraday2_data as data, intraday2_runner as runner, store
from core.research.intraday_data import IST
from core.portfolio import intraday2_paper as paper

router = APIRouter()
PRESETS = json.loads((runner.ROOT / 'dashboard/web/intraday2-presets.json').read_text(encoding='utf-8'))
logger = logging.getLogger(__name__)
_guard = Lock()
_active = None
RUNS = 'live/intraday2/backtests'
INDEX = RUNS + '/index'


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    timeframeMins: Literal[1, 3, 5, 10, 15] = 15
    slippagePct: float = Field(0, ge=0, lt=100)
    entryFillMode: Literal['next_open', 'ocl3', 'close', 'hlc3'] = 'next_open'
    strategy: Literal['ema_ha', 'orb_supertrend', 'sar_rsi', 'fib_zone', 'open_volatile'] = 'orb_supertrend'
    entryStart: str = Field('09:15', pattern=r'^\d{2}:[0-5]\d$')
    entryEnd: str = Field('13:00', pattern=r'^\d{2}:[0-5]\d$')
    exitMode: Literal['wick_touch', 'strict_close'] = 'wick_touch'
    universeFilter: Literal['all', 'top1_gap', 'top2_gap', 'top5_gap', 'fifo'] = 'top2_gap'
    fifoCount: int = Field(4, ge=1, le=50)
    fifoTieBreak: Literal['symbol', 'universe'] = 'symbol'
    indicatorHistory: Literal['carry', 'session'] = 'carry'
    referenceVersion: Literal['v3', 'v4'] = 'v4'
    stAtrMode: Literal['sma', 'rma'] = 'rma'
    paperQuoteExits: bool = False
    openScanStart: Literal['09:14', '09:14:30'] = '09:14'
    gapCapitalMode: Literal['equal_slots', 'per_stock'] = 'equal_slots'
    gapTiming: Literal['entry_start', 'open_915'] = 'entry_start'
    rvolMode: Literal['opt_a', 'opt_b', 'opt_c1', 'opt_c2', 'off'] = 'opt_a'
    minRvol: float = Field(4, ge=0)
    rescan3m: bool = True
    s1FastEma: int = Field(9, ge=2, le=50)
    s1SlowEma: int = Field(20, ge=5, le=200)
    s1BuyRsiMin: float = Field(50, ge=1, le=99)
    s1BuyRsiMax: float = Field(70, ge=1, le=99)
    s1SellRsiMin: float = Field(30, ge=1, le=99)
    s1SellRsiMax: float = Field(50, ge=1, le=99)
    s1EntrySpread: float = Field(.1, ge=0)
    s1SlPct: float = Field(.25, ge=.05, lt=100)
    s1TargetPct: float = Field(1.5, ge=.1, lt=100)
    orbMins: int = Field(15, ge=5, le=60)
    s2TargetPct: float = Field(.7, ge=.1, lt=100)
    stPeriod: int = Field(9, ge=3, le=30)
    s2SlMode: Literal['st_flip', 'fixed_pct'] = 'st_flip'
    s2SlPct: float = Field(.7, ge=.1, lt=100)
    stMult: float = Field(2, ge=1, le=10)
    s3SarStep: float = Field(.02, ge=.01)
    s3SarMax: float = Field(.2, ge=.05)
    s3TargetPct: float = Field(1.8, ge=.1, lt=100)
    s3SlPct: float = Field(.9, ge=.1, lt=100)
    s4Lookback: int = Field(15, ge=5, le=60)
    s4TargetPct: float = Field(2, ge=.1, lt=100)
    s5TargetPct: float = Field(1, ge=.1, lt=100)
    s5ReverseSecs: int = Field(30, ge=1, le=900)
    s5SlMode: Literal['timed', 'fixed_pct'] = 'timed'
    s5SlPct: float = Field(.25, gt=0, lt=100)
    capital: float = Field(100_000, ge=5000, le=1_000_000_000)
    maxTradesPerDay: int = Field(1, ge=1, le=10)
    sizingMode: Literal['mis_5x', 'cash_1x', 'risk_pct'] = 'mis_5x'
    riskPct: float = Field(1.5, ge=.1, le=20)
    compounded: bool = True

    @model_validator(mode='after')
    def check_settings(self):
        if not '09:15' <= self.entryStart <= self.entryEnd < '15:15':
            raise ValueError('Use an ordered entry window between 09:15 and 15:14 IST.')
        if self.strategy == 'ema_ha' and (
            self.s1BuyRsiMin > self.s1BuyRsiMax or self.s1SellRsiMin > self.s1SellRsiMax
        ):
            raise ValueError('Each RSI minimum must be at or below its maximum.')
        if self.strategy == 'sar_rsi' and self.s3SarStep > self.s3SarMax:
            raise ValueError('SAR step must be at or below SAR max.')
        if self.strategy == 'open_volatile' and not self.universeFilter.startswith('top'):
            raise ValueError('Open Volatile requires gap selection.')
        return self


class RunRequest(Settings):
    preset: str
    stocks: list[str] = Field(min_length=1, max_length=50)
    fromDate: date
    toDate: date



class PaperRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preset: str
    stocks: list[str] = Field(min_length=1, max_length=50)
    s2SlMode: Literal['st_flip', 'fixed_pct'] | None = None
    s2SlPct: float | None = Field(None, ge=.1, lt=100)


def available_presets():
    values = dict(PRESETS)
    for preset in paper.saved_presets():
        if preset in values:
            continue
        saved = store.read(paper.key(preset), {})
        config = saved.get('config', {})
        if not config:
            continue
        settings = Settings(**{key: value for key, value in config.items()
                               if key in Settings.model_fields}).model_dump()
        values[preset] = dict(name=f'Archived: {preset}', summary='Previous paper strategy. Recorded settings and results are preserved; new trading is disabled.',
                              settings=settings, saved=True)
    return values


def preset_info(preset):
    if not re.fullmatch(r'[a-z0-9-]{1,80}', preset):
        raise HTTPException(404, 'Unknown Intraday2 strategy.')
    info = PRESETS.get(preset) or available_presets().get(preset)
    if not info:
        raise HTTPException(404, 'Unknown Intraday2 strategy.')
    return info


def active_preset(preset):
    if preset not in PRESETS:
        raise HTTPException(422, 'This strategy is archived. Choose an available strategy.')
    return PRESETS[preset]


def selected_items(stocks):
    data.require_database()
    items = data.universe()
    if len(set(stocks)) != len(stocks) or not set(stocks) <= items.keys():
        raise HTTPException(422, 'Select unique stocks from the production Nifty 50 universe.')
    return {symbol: items[symbol] for symbol in stocks}


def get_run(run_id):
    data.require_database()
    if not re.fullmatch(r'[a-f0-9]{12}', run_id):
        raise HTTPException(404, 'Unknown backtest.')
    status = store.read(f'{RUNS}/{run_id}')
    if not status:
        raise HTTPException(404, 'Backtest not found.')
    if status['status'] == 'running' and _active != run_id:
        with _guard, store.LOCK:
            status = store.read(f'{RUNS}/{run_id}')
            if status['status'] == 'running' and _active != run_id:
                status = dict(status, status='failed', error='The production worker restarted before this run completed.')
                store.write(f'{RUNS}/{run_id}', status)
    return status


def worker(status, items, user):
    global _active
    key = f"{RUNS}/{status['id']}"
    with identity.scope(user):
        try:
            config = status['config']

            def progress(completed):
                status.update(completed=completed)
                store.write(key, status)

            report = runner.invoke(config, runner.historical_inputs(config, items), progress)
            with store.LOCK:
                store.write(key + '/result', report)
                store.write(key, dict(status, status='complete', summary=report['summary']))
        except ValueError as exc:
            store.write(key, dict(status, status='failed', error=str(exc)))
        except Exception:
            logger.exception('Intraday2 backtest failed')
            store.write(key, dict(status, status='failed', error='The production worker could not finish this run.'))
        finally:
            with _guard:
                _active = None


@router.get('/intraday2')
def page():
    return FileResponse(runner.ROOT / 'dashboard/web/intraday2.html')


@router.get('/api/intraday2/options')
def options():
    data.require_database()
    items = data.universe()
    history = data.coverage(items)
    stocks = {symbol: history[item['isin']] for symbol, item in items.items() if item['isin'] in history}
    day = datetime.now(IST).date().isoformat()
    active = next((status for key in store.read(INDEX, [])[:1]
                   if (status := get_run(key))['status'] == 'running'), None)
    archived = {key: value for key, value in available_presets().items() if key not in PRESETS}
    return dict(stocks=sorted(stocks), paperStocks=sorted(items), coverage=stocks, archivedPresets=archived,
                fromDate=min((start for start, _ in stocks.values()), default=day),
                toDate=max((end for _, end in stocks.values()), default=day),
                active=active, presets={key: dict(value, settings=Settings(**value['settings']).model_dump())
                                        for key, value in PRESETS.items()})


@router.get('/api/intraday2/runs')
def runs(preset: str, offset: int = Query(0, ge=0)):
    data.require_database()
    preset_info(preset)
    ids = store.read(f'{INDEX}-{preset}', [])
    return dict(runs=[get_run(run_id) for run_id in ids[offset:offset + 20]], total=len(ids))


@router.post('/api/intraday2/runs', status_code=202)
def create(value: RunRequest):
    global _active
    info = active_preset(value.preset)
    if value.strategy != Settings(**info['settings']).strategy:
        raise HTTPException(422, 'The strategy engine must match the selected preset.')
    expected_fifo = info['settings'].get('universeFilter') == 'fifo'
    if (expected_fifo and value.universeFilter != 'fifo' or
            not expected_fifo and not value.universeFilter.startswith('top')):
        raise HTTPException(422, 'The stock selection rule must match the selected ORB strategy.')
    items = selected_items(value.stocks)
    history = data.coverage(items)
    if value.fromDate > value.toDate or value.toDate >= datetime.now(IST).date():
        raise HTTPException(422, 'Choose an ordered range of past dates.')
    if any(item['isin'] not in history or str(value.fromDate) < history[item['isin']][0]
           or str(value.toDate) > history[item['isin']][1] for item in items.values()):
        raise HTTPException(422, 'Choose a date range within the stored candle coverage of each stock.')
    config = value.model_dump(mode='json')
    with _guard:
        if _active:
            raise HTTPException(409, 'An Intraday2 backtest is already running on the server.')
        run_id = uuid4().hex[:12]
        status = dict(id=run_id, status='running', config=config, completed=0, createdAt=store.now())
        with store.LOCK:
            store.write(f'{RUNS}/{run_id}', status)
            store.write(INDEX, [run_id])
            index = f'{INDEX}-{value.preset}'
            store.write(index, [run_id, *store.read(index, [])])
        _active = run_id
        try:
            Thread(target=worker, args=(status.copy(), items, identity.current()), daemon=True,
                   name='intraday2-backtest').start()
        except RuntimeError:
            _active = None
            raise
    return status


@router.get('/api/intraday2/runs/{run_id}')
def run_status(run_id: str):
    return get_run(run_id)


def result(run_id):
    if get_run(run_id)['status'] != 'complete':
        raise HTTPException(409, 'The backtest report is unavailable.')
    return store.read(f'{RUNS}/{run_id}/result')


@router.get('/api/intraday2/paper')
def paper_status(preset: str):
    data.require_database()
    preset_info(preset)
    return paper.state(preset)


@router.post('/api/intraday2/paper/start')
def paper_start(value: PaperRequest):
    if not identity.username():
        raise HTTPException(403, 'Sign in with a Trader account to run paper trading.')
    info = active_preset(value.preset)
    items = selected_items(value.stocks)
    coverage = data.coverage(items)
    day = datetime.now(IST).date().isoformat()
    if missing := [symbol for symbol, item in items.items()
                   if item['isin'] not in coverage or coverage[item['isin']][0] >= day]:
        raise HTTPException(422, 'No PostgreSQL warm-up history for ' + ', '.join(missing) + '.')
    settings = dict(info['settings'])
    if settings['strategy'] == 'orb_supertrend':
        settings.update(value.model_dump(exclude_none=True, include={'s2SlMode', 's2SlPct'}))
    elif value.s2SlMode is not None or value.s2SlPct is not None:
        raise HTTPException(422, 'ORB stop settings do not apply to Open Volatile.')
    return paper.enable(value.preset, Settings(**settings).model_dump(), items)


class PaperStop(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preset: str


@router.post('/api/intraday2/paper/stop')
def paper_stop(value: PaperStop):
    data.require_database()
    preset_info(value.preset)
    return paper.disable(value.preset)


@router.get('/api/intraday2/paper/history')
def paper_history(preset: str, offset: int = Query(0, ge=0)):
    data.require_database()
    preset_info(preset)
    return paper.history(preset, offset)


@router.get('/api/intraday2/paper/upstox')
def paper_upstox():
    data.require_database()
    items = data.universe()
    if not items:
        raise HTTPException(503, 'The production Nifty 50 universe is empty.')
    try:
        return paper.check_market_data(items.get('INFY') or next(iter(items.values())))
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get('/api/intraday2/paper/chart')
def paper_chart(preset: str, day: date, symbol: str = Query(min_length=1, max_length=32)):
    data.require_database()
    preset_info(preset)
    base = paper.key(preset)
    session = store.read(f'{base}/sessions/{day}')
    if session:
        stocks = session['config']['stocks']
    else:
        schedule = store.read(base, {})
        stocks = schedule.get('config', {}).get('stocks', [])
        if day != datetime.now(IST).date():
            stocks = []
    if symbol not in stocks:
        raise HTTPException(404, 'This stock is outside the paper session.')
    isin = (session or {}).get('instruments', {}).get(symbol) or data.universe().get(symbol, {}).get('isin')
    bars = store.read(f'{paper.MARKET}/{isin}/{day}', []) if isin else []
    if (session or {}).get('config', {}).get('strategy') == 'open_volatile':
        from core.portfolio import open_volatile_paper
        bars = open_volatile_paper.chart(preset, day.isoformat(), symbol)
    fills = [trade for group in ('trades', 'positions') for trade in (session or {}).get(group, [])
             if trade['symbol'] == symbol]
    return dict(bars=bars, fills=fills, source='Sampled paper quotes' if (session or {}).get('config', {}).get('strategy') == 'open_volatile' else 'One-minute provider candles')


@router.get('/api/intraday2/runs/{run_id}/chart')
def backtest_chart(run_id: str, day: date, symbol: str = Query(min_length=1, max_length=32)):
    saved = result(run_id)
    day = day.isoformat()
    fills = [trade for trade in saved['trades'] if trade['symbol'] == symbol and trade['date'] == day]
    if not fills:
        raise HTTPException(404, 'This backtest has no trade for this stock and date.')
    item = data.universe().get(symbol)
    bars = next((bars for _, bars in data.sessions(item['isin'], day, day)), []) if item else []
    return dict(bars=[bar for bar in bars if paper.OPEN <= bar['time'] < '15:30'], fills=fills)


@router.get('/api/intraday2/runs/{run_id}/result')
def report(run_id: str, offset: int = Query(0, ge=0), symbol: str = ''):
    data = result(run_id)
    trades = data.pop('trades')
    stride = max(1, (len(trades) + 249) // 250)
    equity = [data['config']['capital']]
    for start in range(0, len(trades), stride):
        equity.append(trades[min(start + stride, len(trades)) - 1]['equity'])
    if symbol:
        trades = [trade for trade in trades if trade['symbol'] == symbol]
    return dict(data, equity=equity, trades=trades[offset:offset + 50], total=len(trades))


@router.get('/api/intraday2/runs/{run_id}/trades.csv')
def export(run_id: str):
    trades = result(run_id)['trades']
    output = io.StringIO(newline='')
    columns = ('symbol', 'date', 'side', 'entryTime', 'exitTime', 'entryPrice', 'exitPrice',
               'slPrice', 'exitReason', 'qty', 'grossPnl', 'charges', 'netPnl', 'equity')
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    writer.writerows(trades)
    return StreamingResponse(iter([output.getvalue()]), media_type='text/csv',
                             headers={'Content-Disposition': f'attachment; filename="intraday2-{run_id}.csv"'})
