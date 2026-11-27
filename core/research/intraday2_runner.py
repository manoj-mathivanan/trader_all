"""Run the Intraday2 Node engine with temporary files populated from PostgreSQL."""
from datetime import date, timedelta
import json
import logging
import re
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from core.research import intraday2_data

ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


def invoke(config, inputs, progress=lambda _: None):
    node = shutil.which('node')
    if not node:
        raise ValueError('Node.js is required on the Trader server.')
    with TemporaryDirectory(prefix='trader-intraday2-') as temp:
        folder = Path(temp)
        for symbol, bars in inputs:
            if not re.fullmatch(r'[A-Z0-9&-]+', symbol):
                raise ValueError('The production universe contains an unsupported symbol.')
            (folder / (symbol + '.input.json')).write_text(json.dumps(bars), encoding='utf-8')
        request, result = folder / 'request.json', folder / 'result.json'
        request.write_text(json.dumps(config), encoding='utf-8')
        with (folder / 'engine.log').open('w+', encoding='utf-8') as errors:
            with subprocess.Popen(
                [node, str(ROOT / 'scripts/run_intraday2.cjs'), temp, str(request), str(result)],
                stdout=subprocess.PIPE, stderr=errors, text=True, encoding='utf-8',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            ) as process:
                try:
                    for line in process.stdout:
                        progress(json.loads(line)['completed'])
                except Exception:
                    process.kill()
                    raise
                if process.wait():
                    errors.seek(0)
                    logger.error('Intraday2 engine failed: %s', errors.read(4000))
                    raise ValueError('The Intraday2 engine could not complete this run.')
        return json.loads(result.read_text(encoding='utf-8'))


def historical_inputs(config, items):
    start = (date.fromisoformat(config['fromDate']) - timedelta(days=45)).isoformat()
    actual_by_stock = {}
    for symbol in config['stocks']:
        sessions = intraday2_data.sessions(items[symbol]['isin'], start, config['toDate'])
        actual = {day for day, _ in sessions if day >= config['fromDate']}
        if not actual:
            raise ValueError(f'No stored one-minute candles for {symbol} in this date range.')
        actual_by_stock[symbol] = actual
        yield symbol, [bar for _, bars in sessions for bar in bars if '09:15' <= bar['time'] < '15:30']
    expected = set.union(*actual_by_stock.values())
    for symbol, actual in actual_by_stock.items():
        if missing := expected - actual:
            raise ValueError(f'{symbol} is missing {len(missing)} session(s), starting {min(missing)}.')
