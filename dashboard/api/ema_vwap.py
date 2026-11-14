"""Loopback research UI for the frozen, audited EMA/VWAP dataset.

Mounted only by dashboard.shared. Does not start paper or live trading, alter
shared market data, or proxy these research jobs to production.
"""
import csv
from datetime import date, datetime, timezone
from functools import lru_cache
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import Lock, RLock, Thread
from time import sleep
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[2]
LEGACY_DATASET = ROOT/'outputs/friend_v4/real_year'
EXTENDED_DATASET = LEGACY_DATASET.with_name('real_year_20261111')
DEFAULT_DATASET = EXTENDED_DATASET if (EXTENDED_DATASET/'coverage.json').is_file() else LEGACY_DATASET
DATASET = Path(os.environ.get('TRADER_EMA_VWAP_DATASET', DEFAULT_DATASET))
RUNS = Path(os.environ.get('TRADER_EMA_VWAP_RUNS', ROOT/'artifacts/ema_vwap_runs'))
router = APIRouter()
_lock = Lock()
_status_io = RLock()
_active = None
logger = logging.getLogger(__name__)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    stocks: list[str] = Field(min_length=1, max_length=50)
    startDate: date = date(2025, 11, 11)
    endDate: date = date(2026, 11, 10)
    timeframe: Literal[1, 2, 3, 5, 10, 15] = 3
    emaPeriod: int = Field(9, ge=2, le=200)
    targetPct: float = Field(.5, gt=0, le=20)
    minEmaVwapDiffPct: float = Field(.1, ge=0, le=10)
    slSpreadDiff: float = Field(-1, ge=-1000, le=1000)
    bodyPct: float = Field(60, ge=0, le=100)
    capital: float = Field(100000, ge=5000, le=100000000)
    leverage: float = Field(5, ge=1, le=5)
    sizingMode: Literal['full_leverage', 'risk_managed'] = 'full_leverage'
    riskPerTradePct: float = Field(1, gt=0, le=10)
    signalStart: str = Field('09:29', pattern=r'^(09|1[0-5]):[0-5][0-9]$')
    signalEnd: str = Field('15:00', pattern=r'^(09|1[0-5]):[0-5][0-9]$')
    exitTime: str = Field('15:15', pattern=r'^(09|1[0-5]):[0-5][0-9]$')
    direction: Literal['both', 'long', 'short'] = 'both'
    closeConfirmation: Literal['either', 'regular'] = 'either'
    # Accept settings from older clients. New runs always use zero slippage.
    slippageBps: float = Field(0, ge=0, le=100)
    brokeragePct: float = Field(.03, ge=0, le=1)
    brokerageCap: float = Field(20, ge=0, le=1000)

    @model_validator(mode='after')
    def consistent(self):
        if len(set(self.stocks)) != len(self.stocks):
            raise ValueError('Select each stock only once.')
        if self.startDate > self.endDate:
            raise ValueError('Start date must be on or before end date.')
        if not '09:15' <= self.signalStart <= self.signalEnd < self.exitTime <= '15:15':
            raise ValueError('Use 09:15 ≤ first signal ≤ last signal < time exit ≤ 15:15.')
        # A signal must leave a full entry bar before the final exit bar. Otherwise
        # original entry-bar skipping could leave a position open overnight.
        minutes = lambda s: int(s[:2])*60+int(s[3:])
        signal_bucket = minutes(self.signalEnd)//self.timeframe*self.timeframe
        exit_bucket = (minutes(self.exitTime)+self.timeframe-1)//self.timeframe*self.timeframe
        if signal_bucket+self.timeframe >= exit_bucket:
            raise ValueError('Last signal must leave an entry candle before the time-exit candle.')
        return self


def manifest():
    try:
        return json.loads((DATASET/'coverage.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise HTTPException(503, 'The audited one-minute dataset is not available on this machine.')


def run_dir(run_id):
    if not re.fullmatch(r'[a-f0-9]{12}', run_id):
        raise HTTPException(404, 'Unknown run.')
    folder = RUNS/run_id
    if not (folder/'status.json').is_file():
        raise HTTPException(404, 'Run not found.')
    return folder


def save(path, value):
    tmp = path.with_suffix('.tmp')
    with _status_io:
        tmp.write_text(json.dumps(value, allow_nan=False), encoding='utf-8')
        for attempt in range(5):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                sleep(.025 * (attempt + 1))


def read_status(run_id):
    folder = run_dir(run_id)
    with _status_io:
        value = json.loads((folder/'status.json').read_text(encoding='utf-8'))
        if value['status'] in ('queued', 'running') and _active != run_id:
            try:
                summary = json.loads((folder/'result.json').read_text(encoding='utf-8'))['summary']
            except (OSError, ValueError, KeyError):
                value.update(status='failed', message='The run ended before saving a result. Please run it again.')
            else:
                value.update(status='complete', completed=value['total'], summary=summary,
                             message='Backtest complete.')
            try:
                save(folder/'status.json', value)
            except OSError:
                logger.exception('Could not persist recovered EMA/VWAP status for %s', run_id)
        return value


@lru_cache(maxsize=2)
def load_result(run_id):
    folder = run_dir(run_id)
    if read_status(run_id)['status'] != 'complete':
        raise HTTPException(409, 'The result is not ready.')
    return json.loads((folder/'result.json').read_text(encoding='utf-8'))


def worker(run_id, config):
    global _active
    folder = RUNS/run_id
    status = dict(id=run_id, status='running', completed=0, total=len(config['stocks']),
                  createdAt=datetime.now(timezone.utc).isoformat(), config=config,
                  message='Loading saved candles…')
    try:
        save(folder/'status.json', status)
        with (folder/'error.log').open('w', encoding='utf-8') as err:
            with subprocess.Popen([shutil.which('node'), str(ROOT/'scripts/run_ema_vwap.cjs'),
                                        str(DATASET), str(folder/'request.json'), str(folder/'result.json')],
                                       stdout=subprocess.PIPE, stderr=err, text=True, encoding='utf-8',
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
                for line in process.stdout:
                    progress = json.loads(line)
                    status.update(progress, message=f"Tested {progress['completed']} of {progress['total']} stocks")
                    try:
                        save(folder/'status.json', status)
                    except OSError:
                        logger.exception('Could not save EMA/VWAP progress for %s', run_id)
                if process.wait() != 0:
                    raise ValueError('Backtest calculation failed. See the local run error.log for details.')
        result = json.loads((folder/'result.json').read_text(encoding='utf-8'))
        status.update(status='complete', summary=result['summary'], message='Backtest complete.')
    except Exception as exc:
        status.update(status='failed', message=str(exc))
    finally:
        try:
            save(folder/'status.json', status)
        except OSError:
            logger.exception('Could not save final EMA/VWAP status for %s', run_id)
        finally:
            with _lock:
                _active = None


@router.get('/ema-vwap')
def page():
    return FileResponse(ROOT/'dashboard/web/ema-vwap.html')


@router.get('/api/ema-vwap/options')
def options():
    data = manifest()
    stocks = [dict(symbol=s['symbol'], sessions=s['test_sessions']) for s in data['stocks']
              if not s['missing_sessions'] and (DATASET/(s['symbol']+'.input.json')).is_file()]
    defaults = RunRequest(stocks=[s['symbol'] for s in stocks],
                          startDate=data['requested_start'], endDate=data['requested_end']).model_dump(mode='json') if stocks else {}
    return dict(stocks=stocks, start=data['requested_start'], end=data['requested_end'], defaults=defaults,
                ready=len(stocks)==50, activeRun=_active)


@router.post('/api/ema-vwap/runs', status_code=202)
def create(value: RunRequest):
    global _active
    data = manifest()
    known = {s['symbol']: s for s in data['stocks']}
    if any(s not in known or known[s]['missing_sessions'] or not (DATASET/(s+'.input.json')).is_file() for s in value.stocks):
        raise HTTPException(422, 'Choose stocks with complete audited history.')
    if str(value.startDate) < data['requested_start'] or str(value.endDate) > data['requested_end']:
        raise HTTPException(422, f"Available test dates: {data['requested_start']} to {data['requested_end']}.")
    if not shutil.which('node'):
        raise HTTPException(503, 'Node.js is required to run this strategy locally.')
    with _lock:
        if _active:
            raise HTTPException(409, 'A backtest is already running. Wait for it to finish.')
        run_id = uuid4().hex[:12]
        config = value.model_dump(mode='json')
        config['slippageBps'] = 0
        folder = RUNS/run_id
        folder.mkdir(parents=True)
        save(folder/'request.json', config)
        status = dict(id=run_id, status='queued', completed=0, total=len(value.stocks), config=config,
                      createdAt=datetime.now(timezone.utc).isoformat(), message='Queued…')
        save(folder/'status.json', status)
        _active = run_id
        Thread(target=worker, args=(run_id, config), daemon=True).start()
    return status


@router.get('/api/ema-vwap/runs')
def history():
    paths = sorted(RUNS.glob('*/status.json'), key=lambda p:p.stat().st_mtime, reverse=True)[:50]
    return {'runs': [read_status(p.parent.name) for p in paths]}


@router.get('/api/ema-vwap/runs/{run_id}')
def status(run_id: str):
    return read_status(run_id)


@router.get('/api/ema-vwap/runs/{run_id}/result')
def result(run_id: str):
    return {k:v for k,v in load_result(run_id).items() if k != 'trades'}


def selected(run_id, stock, side, month):
    rows = load_result(run_id)['trades']
    return [t for t in rows if (not stock or t['symbol']==stock) and
            (not side or t['side']==side) and (not month or t['date'].startswith(month))]


@router.get('/api/ema-vwap/runs/{run_id}/trades')
def trades(run_id: str, stock: str='', side: str='', month: str='',
           offset: int=Query(0, ge=0), limit: int=Query(100, ge=1, le=200)):
    rows = selected(run_id, stock, side, month)
    return dict(total=len(rows), trades=rows[offset:offset+limit])


@router.get('/api/ema-vwap/runs/{run_id}/trades/{trade_id}/chart')
def trade_chart(run_id: str, trade_id: int):
    report = load_result(run_id)
    rows = report['trades']
    if not 1 <= trade_id <= len(rows) or rows[trade_id-1]['id'] != trade_id:
        raise HTTPException(404, 'Trade not found.')
    trade = rows[trade_id-1]
    symbol, day = trade['symbol'], trade['date']
    source = next((item for item in report['inputs'] if item['symbol'] == symbol), None)
    if source is None or not re.fullmatch(r'[A-Z0-9&-]+', symbol):
        raise HTTPException(409, 'The saved candle reference is unavailable for this trade.')
    node = shutil.which('node')
    if node is None:
        raise HTTPException(503, 'Node.js is required to load the session chart.')
    config = report['config']
    # Use the original archive for charts from runs saved before the extension.
    chart_dataset = DATASET
    if DATASET == EXTENDED_DATASET and report.get('coverage', {}).get('end') == '2026-11-10':
        chart_dataset = LEGACY_DATASET
    try:
        result = subprocess.run(
            [node, str(ROOT/'scripts/ema_vwap_session.cjs'), str(chart_dataset/(symbol+'.input.json')),
             source['sha256'], day, str(config['timeframe']), str(config['emaPeriod'])],
            capture_output=True, text=True, encoding='utf-8', timeout=15,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, 'Could not load the session chart. Try opening the trade again.') from exc
    if result.returncode:
        message = result.stderr.strip()
        if message not in ('The minute data changed since this backtest was saved.', 'The saved minute data is unavailable.'):
            logger.error('EMA/VWAP session chart failed for run %s trade %d: %s', run_id, trade_id, message)
            message = 'Could not read the saved candles for this trade.'
        raise HTTPException(409, message)
    bars = json.loads(result.stdout)
    if not bars:
        raise HTTPException(404, 'No saved candles for this session.')
    return dict(symbol=symbol, date=day, timeframe=config['timeframe'], emaPeriod=config['emaPeriod'], bars=bars)


EXPORT_FIELDS = ['id','symbol','date','side','qty','signalTime','entryTime','entryPrice','exitTime',
                 'exitPrice','exitReason','targetPrice','entryEma9','entryVwap','entrySpreadPct',
                 'signalOpen','signalHigh','signalLow','signalClose','signalHaClose','signalVolume',
                 'exitEma9','exitVwap','grossPnl','brokerage','stt','exchange','ipft','sebi','stamp','gst',
                 'fees','slippage','netBeforeSlippage','net']


@router.get('/api/ema-vwap/runs/{run_id}/export.csv')
def export(run_id: str, stock: str='', side: str='', month: str=''):
    rows = selected(run_id, stock, side, month)
    def generate():
        yield '\ufeff'
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=EXPORT_FIELDS, extrasaction='ignore')
        writer.writeheader()
        yield out.getvalue()
        for i in range(0,len(rows),500):
            out.seek(0);out.truncate(0)
            writer.writerows(rows[i:i+500])
            yield out.getvalue()
    return StreamingResponse(generate(), media_type='text/csv; charset=utf-8',
                             headers={'Content-Disposition':f'attachment; filename="ema-vwap-{run_id}.csv"'})
