const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const report=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-rsi-ma-sar.json','utf8'));
const context=vm.createContext({document:{addEventListener(){}},
  esc:v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;'),
  number:(v,d)=>Number(v).toFixed(d), money:v=>Number(v).toFixed(2), pct:v=>v+'%',
  equitySvg:()=>'<svg></svg>', modal:(title,body)=>{context.result={title,body};},
  sessionStorage:{getItem:()=>null}, report});
vm.runInContext(fs.readFileSync('dashboard/web/intraday-calculator.js','utf8'),context);
vm.runInContext('intradayIndicatorBacktest=report;intradayBacktestDetails(report.id);',context);
assert.equal(context.result.title,'HDFCBANK · RSI / SMA / SAR backtest');
for(const label of ['RSI 14','SMA 20','SAR','Ignored candle','Monitor from','Exit order','Brokerage','Other charges'])
  assert.ok(context.result.body.includes(label),label);
assert.equal((context.result.body.match(/<tr>/g)||[]).length,report.days.length+1);
const html=context.intradayBacktestView();
assert.ok(html.includes('Long / Short'));
assert.ok(html.includes('hdfcbank-rsi-ma-sar'));
assert.ok(!context.result.body.includes('undefined'));
assert.ok(!context.result.body.includes('NaN'));
console.log('Indicator backtest listing, both directions, indicator ledger, skip times and charges passed.');
context.twoMinute=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-rsi-ema-sar-vwap-2m.json','utf8'));
vm.runInContext('intradayTwoMinuteBacktest=twoMinute;intradayBacktestDetails(twoMinute.id);',context);
assert.equal(context.result.title,'HDFCBANK · 2m RSI / EMA / SAR / VWAP backtest');
for(const label of ['EMA 20','VWAP','Wicks / range','Entry fill candle','Entry trigger','Signal completed','100000.00','500000.00'])
  assert.ok(context.result.body.includes(label),label);
assert.ok(context.result.body.includes('subsequent breakout'));
assert.ok(!context.result.body.includes('SMA 20'));
assert.ok(!context.result.body.includes('signal candle close one minute later'));
assert.ok(!context.result.body.includes('undefined'));
assert.ok(!context.result.body.includes('NaN'));
assert.equal((context.result.body.match(/<tr>/g)||[]).length,context.twoMinute.days.length+1);
const both=context.intradayBacktestView();
assert.ok(both.includes('hdfcbank-rsi-ma-sar'));
assert.ok(both.includes('hdfcbank-rsi-ema-sar-vwap-2m'));
console.log('Two-minute breakout report, EMA/VWAP, wick ratio, equity vs buying power and old report retention passed.');

assert.equal(context.twoMinute.config.wick_filter_enabled,false);
assert.ok(context.result.body.includes('Wick filter disabled'));
assert.ok(!context.result.body.includes('Combined wicks ≤30%'));
