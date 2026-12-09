'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {executeSingleSymbolBacktest} = require('../core/research/intraday2_engine.cjs');
const {enrichBarsWithIndicators} = require('../core/research/intraday2_engine.cjs');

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
assert.deepEqual(run(candles, {entryEndMins:570}), []);
const [position] = run(candles, {});
const [historicalNextOpen] = run([...candles,bar('15:15',915,108.4,108.4,108.4,108.4)],
  {paper:false,entryFillMode:'next_open'});
assert.equal(historicalNextOpen.entryTime,day+' 09:45');
assert.equal(historicalNextOpen.entryPrice,108);
assert.equal(historicalNextOpen.exitPrice,108.4);
assert.deepEqual(run(candles.slice(0,-1),{paper:false,entryFillMode:'next_open'}),[]);
const gapStopBars=[...candles,bar('10:00',600,90,92,89,91)];
assert.equal(run(gapStopBars,{paper:false,entryFillMode:'next_open'})[0].exitPrice,90);
assert.deepEqual(run(candles,{paper:false,entryFillMode:'next_open',entryEndMins:570}),[]);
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

const signalBar = {...candles[2], emaFast:104, emaSlow:102, haBull:true, rsi:55, sarDir:1};
const entryBar = bar('09:45',585,108,108,108,108);
const previousBar = {...candles[1], sarDir:-1};
const assertLevels = ([trade], target, stop) => {
  assert.equal(trade.entryPrice,108);
  assert.ok(Math.abs(trade.target - target) < 1e-9);
  assert.ok(Math.abs(trade.slPrice - stop) < 1e-9);
};
assertLevels(run([prior, previousBar, signalBar, entryBar], {
  strategy:'ema_ha', s1BuyRsiMin:50, s1BuyRsiMax:70, s1EntrySpread:.1, s1SlPct:.25, s1TargetPct:1.5,
}), 109.62, 101.745);
assertLevels(run([prior, previousBar, signalBar, entryBar], {
  strategy:'sar_rsi', s3SlPct:.9, s3TargetPct:1.8,
}), 109.944, 107.028);
const swing = Array.from({length: 5}, (_, index) => ({...prior, mins: 840 + index * 15}));
assertLevels(run([...swing, {...signalBar, low:99}, entryBar], {
  strategy:'fib_zone', s4Lookback:5, s4TargetPct:2,
}), 110.16, 97);
console.log('Intraday2 waits for a completed signal and uses the next open, including square-off.');

// A closed first stock retains its slot; open positions must be capped too.
const {selectPaperCandidates} = require('../core/research/intraday2_engine.cjs');
const candidate = (symbol, time, extra = {}) => ({symbol, date: day,
  entryTime: `${day} ${time}`, entryPrice: 100, slPrice: 98, ...extra});
const signals = [candidate('LATE','10:15'), candidate('FIRST','09:45',{exitPrice:101}),
  candidate('SECOND','10:00'), candidate('FIRST','10:30')];
const fifoConfig = {universeFilter:'fifo', fifoCount:2, capital:100000,
  sizingMode:'mis_5x', stocks:['FIRST','SECOND','LATE']};
const accepted = selectPaperCandidates(signals, fifoConfig);
assert.deepEqual(accepted.map(t => t.symbol), ['FIRST','SECOND','FIRST']);
assert.ok(accepted.every(t => t.qty === 2500));
assert.equal(selectPaperCandidates(signals, {...fifoConfig, sizingMode:'cash_1x'})[0].qty, 500);
assert.equal(selectPaperCandidates(signals, {...fifoConfig, sizingMode:'risk_pct', riskPct:1})[0].qty, 250);
console.log('Paper FIFO caps distinct daily stocks across closed and open trades and sizes equal slots.');

const tied = [candidate('Z','09:45'),candidate('A','09:45'),candidate('M','09:45')];
assert.deepEqual(selectPaperCandidates(tied,{...fifoConfig,fifoCount:2}).map(t=>t.symbol),['A','M']);
assert.deepEqual(selectPaperCandidates([...tied].reverse(),{...fifoConfig,fifoCount:2}).map(t=>t.symbol),['A','M']);
// Watching 50 symbols must not dilute the four selected gap slots. Sizing must
// respect the selected mode and permit a zero quantity when a slot cannot buy.
const gapConfig={...fifoConfig,universeFilter:'top2_gap',stocks:Array.from({length:50},(_,i)=>String(i))};
assert.equal(selectPaperCandidates([candidate('A','09:45')],gapConfig)[0].qty,1250);
assert.equal(selectPaperCandidates([candidate('A','09:45')],{...gapConfig,sizingMode:'cash_1x'})[0].qty,250);
assert.equal(selectPaperCandidates([candidate('A','09:45')],{...gapConfig,sizingMode:'risk_pct',riskPct:1})[0].qty,125);
assert.deepEqual(selectPaperCandidates([candidate('A','09:45',{entryPrice:30000})],{...gapConfig,sizingMode:'cash_1x'}),[]);
assert.deepEqual(selectPaperCandidates([candidate('A','09:45',{entryPrice:1e9}),candidate('B','09:45')],{...fifoConfig,fifoCount:1}).map(t=>t.symbol),['B']);
assert.deepEqual(selectPaperCandidates(tied,{...fifoConfig,fifoCount:2,stocks:['Z','A','M'],fifoTieBreak:'universe'}).map(t=>t.symbol),['Z','A']);
assert.equal(selectPaperCandidates([candidate('A','09:45')],{...gapConfig,gapCapitalMode:'per_stock'})[0].qty,5000);
assert.equal(selectPaperCandidates([candidate('A','09:45')],{...gapConfig,paper:true})[0].qty,100);
const dailyResetBars=[{...prior,open:109,high:110,low:108,close:109,volume:100},
  {...bar('09:15',555,95,96,90,91),volume:100}];
const indicatorConfig={s1FastEma:9,s1SlowEma:20,stPeriod:8,stMult:2,s3SarStep:.02,s3SarMax:.2};
const carried=enrichBarsWithIndicators(structuredClone(dailyResetBars),indicatorConfig);
const reset=enrichBarsWithIndicators(structuredClone(dailyResetBars),{...indicatorConfig,indicatorHistory:'session'});
assert.equal(carried[1].stDir,-1);
assert.equal(reset[1].stDir,1);
assert.equal(reset[1].stLine,81);
assert.equal(reset.length,2); // Preserve opening and warm-up bars for execution/scanning.

async function testPreviewWithOlderServer(saved = false) {
  const featured = require('../dashboard/web/intraday2-presets.json');
  const nodes = new Map();
  const calls = [];
  const context = vm.createContext({
    document: {querySelector(selector) {
      if (!nodes.has(selector)) nodes.set(selector, {classList: {toggle() {}}, addEventListener() {}});
      return nodes.get(selector);
    }},
    window: {addEventListener() {}},
    location: {hash: '#sar-rsi/papertrade'},
    clearTimeout,
    async fetch(url) {
      calls.push(url);
      const payload = url.startsWith('/static/') ? featured : {
        stocks: [], paperStocks: [], coverage: {},
        presets: {'orb-7-1': {name: 'Quick Range Breakout', saved, settings: {strategy: 'orb_supertrend'}}},
      };
      return {ok: true, json: async () => payload};
    },
  });
  await vm.runInContext(fs.readFileSync('dashboard/web/intraday2.js', 'utf8'), context);
  const navigation = nodes.get('#presets').innerHTML;
  for (const {name} of Object.values(featured)) assert.ok(navigation.includes(name));
  assert.doesNotMatch(navigation, /Quick Range Breakout/);
  assert.match(nodes.get('#status').textContent, /available to preview/);
  assert.deepEqual(calls, ['/api/intraday2/options', '/static/intraday2-presets.json']);
}

Promise.all([testPreviewWithOlderServer(), testPreviewWithOlderServer(true)]).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
