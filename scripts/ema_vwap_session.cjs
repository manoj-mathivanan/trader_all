'use strict';

const fs = require('node:fs');
const crypto = require('node:crypto');
const {indicatorBarsFor} = require('../core/research/ema_vwap_engine.cjs');

const [filename, hash, date, interval, period] = process.argv.slice(2);
try {
  const source = fs.readFileSync(filename);
  if (crypto.createHash('sha256').update(source).digest('hex') !== hash) {
    throw new Error('The minute data changed since this backtest was saved.');
  }
  // Include all prior candles so the EMA has the same warmup as the run.
  const history = JSON.parse(source).filter(bar => bar.date <= date);
  const bars = indicatorBarsFor(history, {timeframe:Number(interval), emaPeriod:Number(period)})
    .filter(bar => bar.date === date)
    .map(({time, open, high, low, close, volume, ema9, vwap}) => ({
      time, timestamp:Date.parse(`${date}T${time}:00+05:30`),
      open, high, low, close, volume, ema:ema9, vwap
    }));
  process.stdout.write(JSON.stringify(bars));
} catch (error) {
  process.stderr.write(error.code === 'ENOENT' ? 'The saved minute data is unavailable.' : error.message);
  process.exitCode = 1;
}
