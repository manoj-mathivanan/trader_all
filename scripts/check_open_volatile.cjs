'use strict';
// Execute only reviewed calculation functions from the reference HTML in an
// isolated VM (no network, DOM, broker or Python execution). Both tools receive
// the identical archived minute candles, not original execution CSVs.
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const crypto = require('node:crypto'), os = require('node:os'), cp = require('node:child_process');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const [reference, inputFile, destination = path.join(root, 'outputs/open-volatile-dec8')] = process.argv.slice(2);
if (!reference || !inputFile) throw new Error('Usage: node scripts/check_open_volatile.cjs <reference.html> <candles.json> [output]');
const source = fs.readFileSync(reference, 'utf8');
const input = JSON.parse(fs.readFileSync(inputFile, 'utf8').replace(/^\uFEFF/, ''));
const engine = require('../core/research/intraday2_engine.cjs');
const names = ['minsToTimeStr','resampleBars','enrichBarsWithIndicators','buildAllowedSymbolsByDate',
  'computeEntryPrice','computeZerodhaIntradayCharges','executeSingleSymbolBacktest','applyFifoDailyCap',
  'computeTradePositionSize','runPortfolioBacktest'];
const v4 = source.includes('function getDailyCapitalSlotCount(');
if (v4) names.push('getDailyCapitalSlotCount');
const functions = names.map(name => {
  const start = source.indexOf('    function '+name+'(');
  assert.ok(start >= 0, name);
  const next = /\n    (?:async )?function \w+\(/.exec(source.slice(start+1));
  assert.ok(next, name);
  return source.slice(start, start+1+next.index);
}).join('\n');
const day = '2026-12-08', raw = structuredClone(input.days[day]);
for (const [symbol, bars] of Object.entries(raw)) {
  for (const b of bars) b.mins = +b.time.slice(0,2)*60 + +b.time.slice(3);
  const test = bars.filter(b => b.date === day);
  assert.equal(test.length, 375, symbol+' complete session');
  assert.ok(bars.some(b => b.date < day), symbol+' prior close');
  for (const [i,b] of test.entries()) assert.equal(b.mins,555+i,symbol+' minute continuity');
}
const sha = x => crypto.createHash('sha256').update(x).digest('hex');
const report = {day, referenceSHA256:sha(source),inputSHA256:sha(fs.readFileSync(inputFile)),
  usesOriginalExecutions:false, stocks:Object.keys(raw).length,
  limitation:'Reference candle-close reversal approximation. Does not validate 30-second tick exits or the pre-open basket. Paper runs separately on observed quotes.', scenarios:[]};
const temp = fs.mkdtempSync(path.join(os.tmpdir(),'open-volatile-parity-'));
try {
  for (const [symbol,bars] of Object.entries(raw)) fs.writeFileSync(path.join(temp,symbol+'.input.json'),JSON.stringify(bars));
  for (const timeframeMins of [15,1]) for (const rvolMode of ['off','opt_a','opt_b','opt_c1','opt_c2']) {
    const cfg = {...input.configs['orb-vwap-supertrend'], strategy:'open_volatile', preset:'open-volatile',
      fromDate:day,toDate:day,paper:false,stocks:Object.keys(raw),timeframeMins,rvolMode,
      gapTiming:'open_915',universeFilter:'top2_gap',gapCapitalMode:'per_stock',
      indicatorHistory:'carry',fifoTieBreak:'universe',entryStart:'09:15',entryEnd:'13:00',
      entryStartMins:555,entryEndMins:780,s5TargetPct:1,s5ReverseSecs:30,compounded:true};
    if (v4) Object.assign(cfg,{referenceVersion:'v4',stAtrMode:'rma',stPeriod:9});
    const state = {...cfg,datasets:structuredClone(raw),selectedSymbols:new Set(cfg.stocks),trades:[],equityCurve:[]};
    const context = vm.createContext({STATE:state,showToast(){},renderBacktestResults(){}});
    vm.runInContext(functions,context,{timeout:1000});
    vm.runInContext('runPortfolioBacktest()',context,{timeout:60000});
    const friend = JSON.parse(JSON.stringify(state.trades));
    fs.writeFileSync(path.join(temp,'request.json'),JSON.stringify(cfg));
    const run = cp.spawnSync(process.execPath,[path.join(root,'scripts/run_intraday2.cjs'),temp,
      path.join(temp,'request.json'),path.join(temp,'result.json')],{encoding:'utf8',timeout:60000});
    assert.equal(run.status,0,run.stderr);
    const ours = JSON.parse(fs.readFileSync(path.join(temp,'result.json')));
    const key = t => t.symbol+' '+t.entryTime;
    const a=[...ours.trades].sort((a,b)=>key(a).localeCompare(key(b)));
    const b=[...friend].sort((a,b)=>key(a).localeCompare(key(b)));
    const fields=['symbol','side','entryTime','exitTime','entryPrice','exitPrice','qty','slPrice','exitReason','grossPnl','charges','netPnl'];
    const differences=[];
    if (a.length!==b.length) differences.push({field:'count',ours:a.length,friend:b.length});
    for(let i=0;i<Math.max(a.length,b.length);i++) for(const f of fields) {
      const x=a[i]?.[f],y=b[i]?.[f];
      if(typeof x==='number'&&typeof y==='number'?Math.abs(x-y)>1e-7:x!==y)
        differences.push({trade:i,field:f,ours:x,friend:y});
    }
    report.scenarios.push({timeframeMins,rvolMode,config:cfg,passed:!differences.length,differences,
      ours:ours.trades,friend,summary:ours.summary,engineSHA256:ours.engineSHA256,strategySHA256:ours.strategySHA256});
    console.log(JSON.stringify({timeframeMins,rvolMode,trades:a.length,passed:!differences.length,
      gross:ours.summary.gross,net:ours.summary.net,differences:differences.slice(0,3)}));
  }
} finally { fs.rmSync(temp,{recursive:true,force:true}); }
fs.mkdirSync(destination,{recursive:true});
fs.writeFileSync(path.join(destination,'comparison.json'),JSON.stringify(report,null,2));
const esc=x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
let html='<!doctype html><meta charset="utf-8"><title>December 8 Open Volatile comparison</title><style>body{font:15px/1.5 system-ui;max-width:1400px;margin:32px auto;padding:0 24px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #ccd5df;padding:8px;text-align:left}th{background:#edf3fa}.note{background:#fff3d8;padding:16px}</style><h1>December 8: Open Volatile</h1><p class="note">'+esc(report.limitation)+'</p><p>Both implementations execute independently on the same '+report.stocks+' stocks and archived minute candles, with a 1% target, 30-second reversal setting, top 2 gap up/down and INR 100,000 capital per stock. No original executions are used.</p>';
for(const s of report.scenarios){
 html+='<h2>'+s.timeframeMins+' minute / '+s.rvolMode+' — '+(s.passed?'MATCH':'DIFFERENCES')+'</h2><p>Trades '+s.ours.length+'; gross INR '+s.summary.gross.toFixed(2)+'; modeled net INR '+s.summary.net.toFixed(2)+'</p><table><tr><th>Stock / side</th><th>Our entry</th><th>Friend entry</th><th>Our exit</th><th>Friend exit</th><th>Our / friend quantity</th><th>Our / friend gross</th></tr>';
 for(const t of s.ours){const f=s.friend.find(f=>f.symbol===t.symbol&&f.entryTime===t.entryTime);html+='<tr>'+[t.symbol+' '+t.side,t.entryTime+' @ '+t.entryPrice,f?f.entryTime+' @ '+f.entryPrice:'Missing',t.exitTime+' @ '+t.exitPrice,f?f.exitTime+' @ '+f.exitPrice:'Missing',t.qty+' / '+f?.qty,t.grossPnl.toFixed(2)+' / '+f?.grossPnl.toFixed(2)].map(x=>'<td>'+esc(x)+'</td>').join('')+'</tr>';}
 html+='</table>';
}
fs.writeFileSync(path.join(destination,'comparison.html'),html);
assert.ok(report.scenarios.every(s=>s.passed),'Reference parity failed; inspect comparison.json');
