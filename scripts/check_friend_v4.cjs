'use strict';
// Independent reference calculations on shared candles. No source UI, generated
// broker code, original execution ledgers or network calls are executed.
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict');
const crypto=require('node:crypto'),engine=require('../core/research/intraday2_engine.cjs');
const [reference,inputFile,output='outputs/friend-dashboard-v4/orb-fifo.json']=process.argv.slice(2);
const source=fs.readFileSync(reference,'utf8'),input=JSON.parse(fs.readFileSync(inputFile,'utf8').replace(/^\uFEFF/,''));
const names=['minsToTimeStr','resampleBars','enrichBarsWithIndicators','buildAllowedSymbolsByDate',
 'computeEntryPrice','computeZerodhaIntradayCharges','executeSingleSymbolBacktest','applyFifoDailyCap',
 'getDailyCapitalSlotCount','computeTradePositionSize','runPortfolioBacktest'];
const functions=names.map(name=>{
 const start=source.indexOf('    function '+name+'(');assert.ok(start>=0,name);
 const next=/\n    (?:async )?function \w+\(/.exec(source.slice(start+1));assert.ok(next,name);
 return source.slice(start,start+1+next.index);
}).join('\n');
const sha=b=>crypto.createHash('sha256').update(b).digest('hex');
const report={referenceSHA256:sha(source),inputSHA256:sha(fs.readFileSync(inputFile)),
 methodology:'Same candles and carry history; source legacy OCL3 fill mode. Our raw candle-start labels are converted to source completion labels explicitly. Production keeps causal next-open entries.',scenarios:[]};
const closeLabel=(stamp,tf)=>{
 const m=Math.min(930,+stamp.slice(11,13)*60 + +stamp.slice(14,16)+tf);
 return stamp.slice(0,10)+' '+String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
};
for(const day of ['2026-12-04','2026-12-08']) for(const preset of ['orb-fifo','orb-vwap-supertrend'])
 for(const s2SlMode of ['st_flip','fixed_pct']) {
 const cfg={...input.configs[preset],fromDate:day,toDate:day,strategy:'orb_supertrend',referenceVersion:'v4',
  stAtrMode:'rma',stPeriod:9,s2SlMode,s2SlPct:.7,indicatorHistory:'carry',entryFillMode:'ocl3',
  paper:false,paperQuoteExits:false,entryStartMins:555,entryEndMins:780,compounded:true,fifoTieBreak:'universe'};
 const raw=structuredClone(input.days[day]);
 for(const s of cfg.stocks){
  const seen=new Set();
  for(const b of raw[s]){b.mins=+b.time.slice(0,2)*60 + +b.time.slice(3);assert.ok(!seen.has(b.date+' '+b.time));seen.add(b.date+' '+b.time);}
  assert.equal(raw[s].filter(b=>b.date===day).length,375,s+' full session');
 }
 const state={...cfg,datasets:structuredClone(raw),selectedSymbols:new Set(cfg.stocks),trades:[],equityCurve:[]};
 const ctx=vm.createContext({STATE:state,showToast(){},renderBacktestResults(){}});
 vm.runInContext(functions,ctx,{timeout:1000});vm.runInContext('runPortfolioBacktest()',ctx,{timeout:60000});
 const friend=JSON.parse(JSON.stringify(state.trades)),map={};
 for(const s of cfg.stocks)map[s]=engine.enrichBarsWithIndicators(engine.resampleBars(raw[s],cfg.timeframeMins),cfg);
 const allowed=engine.buildAllowedSymbolsByDate(map,cfg),candidates=[];
 for(const s of cfg.stocks)candidates.push(...engine.executeSingleSymbolBacktest(s,map[s],allowed,cfg));
 const ours=engine.scoreTrades(candidates,cfg).map(t=>({...t,rawEntryTime:t.entryTime,rawExitTime:t.exitTime,
  entryTime:closeLabel(t.entryTime,cfg.timeframeMins),exitTime:closeLabel(t.exitTime,cfg.timeframeMins)}));
 const key=t=>t.symbol+' '+t.entryTime;
 const a=[...ours].sort((a,b)=>key(a).localeCompare(key(b))),b=[...friend].sort((a,b)=>key(a).localeCompare(key(b)));
 const fields=['symbol','side','entryTime','exitTime','entryPrice','exitPrice','qty','slPrice','exitReason','grossPnl','charges','netPnl'];
 const differences=[];
 if(a.length!==b.length)differences.push({field:'count',ours:a.length,friend:b.length});
 for(let i=0;i<Math.max(a.length,b.length);i++)for(const field of fields){
  const x=a[i]?.[field],y=b[i]?.[field];
  if(typeof x==='number'&&typeof y==='number'?Math.abs(x-y)>1e-7:x!==y)differences.push({trade:i,field,ours:x,friend:y});
 }
 // Also compare every Supertrend observation, not just the trades it produced.
 for(const s of cfg.stocks){
  const referenceBars=ctx.enrichBarsWithIndicators(ctx.resampleBars(structuredClone(raw[s]),cfg.timeframeMins));
  assert.equal(referenceBars.length,map[s].length);
  for(let i=0;i<referenceBars.length;i++)for(const field of ['stDir','stLine']){
   const x=map[s][i][field],y=referenceBars[i][field];
   if(Math.abs(x-y)>1e-7)throw new Error(s+' '+field+' indicator mismatch');
  }
 }
 report.scenarios.push({day,preset,s2SlMode,passed:!differences.length,config:cfg,ours,friend,differences});
 console.log(JSON.stringify({day,preset,s2SlMode,trades:ours.length,passed:!differences.length,differences:differences.slice(0,3)}));
}
fs.mkdirSync(path.dirname(output),{recursive:true});fs.writeFileSync(output,JSON.stringify(report,null,2));
assert.ok(report.scenarios.every(s=>s.passed),'Version 4 ORB/FIFO parity failed');
