'use strict';

const assert = require('node:assert/strict');
const {executeSingleSymbolBacktest} = require('../core/research/intraday2_engine.cjs');

const prior = {date:'2026-11-25', time:'15:15', mins:915, open:100, high:102, low:97, close:100};
const day = '2026-11-26';
const bar = (time, mins, open, high, low, close) =>
  ({date:day, time, mins, open, high, low, close, stDir:1, stLine:98, vwap:99});

const candles = [
  prior,
  bar('09:15',555,100,101,98,100),
  bar('09:30',570,100,107,100,106),
  bar('09:45',585,108,108,108,108),
];
const config = {
  paper:true, paperStart:555, paperStop:915, paperCutoff:586, paperEntryMinutes:[585],
  strategy:'orb_supertrend', timeframeMins:15, orbMins:15, entryStartMins:555, entryEndMins:780,
  fromDate:day, toDate:day, s2TargetPct:1, slippagePct:0, maxTradesPerDay:1, exitMode:'wick_touch'
};
const run = (bars, settings) => executeSingleSymbolBacktest('INFY', bars, null, {...config, ...settings});
assert.deepEqual(run(candles.slice(0,-1), {paperCutoff:584}), []);
assert.deepEqual(run(candles, {paperStart:586}), []);
assert.deepEqual(run(candles, {paperEntryMinutes:[]}), []);
assert.deepEqual(run(candles, {paperStop:585}), []);
const [position] = run(candles, {});
assert.equal(position.entryPrice,108);
assert.equal(position.entryTime,day+' 09:45');
assert.equal(position.exitPrice,undefined);
assert.equal(position.target,109.08);
const [closed] = run([...candles.slice(0,-1), bar('09:45',585,108,110,98,109)], {paperCutoff:600});
assert.equal(closed.exitReason,'Stop Loss Hit');
assert.equal(closed.exitPrice,98);
const [squareOff] = run([...candles, bar('15:15',915,108.4,108.4,108.4,108.4)], {paperCutoff:916});
assert.equal(squareOff.exitPrice,108.4);
assert.match(squareOff.exitReason,/Square-Off/);
console.log('Intraday2 waits for a completed signal and uses the next open, including square-off.');
