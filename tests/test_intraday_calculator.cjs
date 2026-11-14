const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const context=vm.createContext({document:{addEventListener(){}}});
vm.runInContext(fs.readFileSync('dashboard/web/intraday-calculator.js','utf8'),context);
const calculate=input=>{context.input=input;return vm.runInContext('intradayCalculate(input)',context);};
const base={price:1000,movement:1,capital:10000,success:true};
const win=calculate(base);
assert.equal(win.quantity,50);assert.equal(win.gross,500);assert.equal(win.exit,1010);
// Independent per-order tariff calculation at a notional below the brokerage cap.
const expected=30.15+12.625+100500*.0000307+.1005+1.5+.18*(30.15+100500*.0000307+.1005);
assert.ok(Math.abs(win.charges-expected)<1e-8);
assert.ok(Math.abs(win.net-(500-expected))<1e-8);
assert.equal(calculate({...base,success:false}).gross,-500);
assert.equal(calculate({...base,direction:'short'}).gross,500);
assert.equal(calculate({...base,direction:'short',success:false}).gross,-500);
assert.equal(calculate({...base,capital:100}).charges,0);
assert.equal(calculate({...base,price:3000}).quantity,16);
assert.equal(calculate({...base,movement:0}).gross,0);
assert.equal(calculate({...base,capital:0}).balance,0);
assert.ok(calculate({...base,movement:.001}).net<0);
assert.equal(calculate({...base,capital:100000}).fees.brokerage,40);
for(const input of [{...base,price:0},{...base,price:NaN},{...base,movement:100},{...base,capital:-1}])assert.equal(calculate(input),null);
console.log('Intraday whole-share leverage, long/short outcomes, fees, caps and invalid inputs passed.');

// Exercise the summary and complete ledger using the generated report.
context.report=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-target.json','utf8'));
vm.runInContext(`
  intradayBacktest=report;
  function esc(v){return String(v).replaceAll('<','&lt;');}
  function money(v){return Number(v).toFixed(2);}
  function number(v){return String(v);}
  function pct(v){return String(v)+'%';}
  function equitySvg(curve){return '<svg data-points="'+curve.length+'"></svg>';}
  function modal(title,body){globalThis.detail={title,body};}
  globalThis.summary=intradayBacktestView();
  intradayBacktestDetails();
`,context);
assert.ok(context.summary.includes('259 / 235'));
assert.ok(context.summary.includes('169516.03'));
assert.ok(context.detail.body.includes('<svg data-points="495">'));
assert.ok(context.detail.body.includes('2024-11-04'));
assert.ok(context.detail.body.includes('2026-11-03'));
assert.equal((context.detail.body.match(/>Failure<\/td>/g)||[]).length,235);
assert.equal((context.detail.body.match(/>Success<\/td>/g)||[]).length,259);
context.shortReport=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-short-target.json','utf8'));
vm.runInContext('intradayShortBacktest=shortReport; globalThis.summary=intradayBacktestView(); intradayBacktestDetails(shortReport.id);',context);
assert.ok(context.summary.includes('249 / 245'));
assert.ok(context.summary.includes('259 / 235'));
assert.ok(context.detail.title.includes('Short'));
assert.ok(context.detail.body.includes('Sell · 09:30'));
assert.ok(context.detail.body.includes('Buy back / minute'));
assert.ok(context.detail.body.includes('155993.97'));
console.log('Backtest summary, capital graph input and all 494 daily ledger rows passed.');


context.pullbackReport=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-short-pullback.json','utf8'));
context.rangeReport=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-short-range.json','utf8'));
vm.runInContext('intradayPullbackBacktest=pullbackReport; intradayRangeBacktest=rangeReport; globalThis.summary=intradayBacktestView(); intradayBacktestDetails(rangeReport.id);',context);
assert.equal((context.summary.match(/class="intraday-backtest-row"/g)||[]).length,4);
assert.ok(context.summary.includes('Short downtrend pullback'));
assert.ok(context.summary.includes('Short range rejection'));
assert.ok(context.detail.body.includes('Stop '));
assert.ok(context.detail.body.includes('signal '));
assert.ok(context.detail.body.includes('out-of-sample'));
assert.ok(context.detail.body.includes('Sell / entry minute'));
assert.ok(!context.detail.title.includes('09:30'));
vm.runInContext('intradayBacktest=null; intradayBacktestError="Baseline unavailable"; globalThis.summary=intradayBacktestView(); intradayBacktestDetails(pullbackReport.id);',context);
assert.ok(context.summary.includes('Baseline unavailable'));
assert.ok(context.summary.includes('Short range rejection'));
assert.ok(context.detail.body.includes('0 target successes / 0 failures'));
console.log('Signal entries, stops, skipped sessions, zero-trade results and partial report availability passed.');

context.smallReport=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-target02.json','utf8'));
vm.runInContext('intradaySmallTargetBacktest=smallReport; globalThis.summary=intradayBacktestView(); intradayBacktestDetails(smallReport.id);',context);
assert.ok(context.summary.includes('387 / 107'));
assert.ok(context.detail.body.includes('sell at +0.2%'));
assert.ok(context.detail.body.includes('146924.51'));
assert.ok(context.detail.title.includes('Long'));
console.log('Independent 0.2% long target summary and daily report passed.');

context.smallShortReport=JSON.parse(fs.readFileSync('dashboard/reports/hdfcbank-short-target02.json','utf8'));
vm.runInContext('intradaySmallShortBacktest=smallShortReport; globalThis.summary=intradayBacktestView(); intradayBacktestDetails(smallShortReport.id);',context);
assert.ok(context.summary.includes('406 / 88'));
assert.ok(context.detail.body.includes('buy back at \u22120.2%'));
assert.ok(context.detail.body.includes('210077.01'));
assert.ok(context.detail.title.includes('Short'));
console.log('Independent 0.2% short target summary and daily report passed.');

context.relianceLong=JSON.parse(fs.readFileSync('dashboard/reports/reliance-target02.json','utf8'));
context.relianceShort=JSON.parse(fs.readFileSync('dashboard/reports/reliance-short-target02.json','utf8'));
vm.runInContext('intradayRelianceLong=relianceLong; intradayRelianceShort=relianceShort; globalThis.summary=intradayBacktestView(); intradayBacktestDetails(relianceLong.id);',context);
assert.ok(context.summary.includes('RELIANCE'));
assert.ok(context.summary.includes('398 / 96'));
assert.ok(context.detail.title.includes('Reliance Industries Ltd.'));
assert.ok(context.detail.title.includes('Long'));
assert.ok(context.detail.body.includes('89739.69'));
vm.runInContext('intradayBacktestDetails(relianceShort.id);',context);
assert.ok(context.detail.title.includes('Reliance Industries Ltd.'));
assert.ok(context.detail.title.includes('Short'));
assert.ok(context.detail.body.includes('142296.96'));
console.log('RELIANCE long and short reports, stock-specific headings and capital totals passed.');
