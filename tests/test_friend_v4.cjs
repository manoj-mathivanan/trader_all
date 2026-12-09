'use strict';
const assert=require('node:assert/strict');
const engine=require('../core/research/intraday2_engine.cjs');
const day='2026-12-08';
const config={strategy:'orb_supertrend',timeframeMins:15,orbMins:15,entryStartMins:555,entryEndMins:780,
 fromDate:day,toDate:day,s2TargetPct:1,s2SlMode:'fixed_pct',s2SlPct:1,slippagePct:0,maxTradesPerDay:1,exitMode:'wick_touch',
 paper:true,paperQuoteExits:true,paperStart:555,paperStop:915,paperCutoff:586,paperEntryMinutes:[585]};
const bar=(time,mins,open,high,low,close)=>({date:day,time,mins,open,high,low,close,stDir:1,stLine:98,vwap:99});
const bars=[{...bar('15:15',915,100,102,97,100),date:'2026-12-07'},
 bar('09:15',555,100,101,98,100),bar('09:30',570,100,107,100,106),bar('09:45',585,108,120,80,100)];
const [pos]=engine.executeSingleSymbolBacktest('INFY',bars,null,config);
assert.equal(pos.entryPrice,108);
assert.equal(pos.slPrice,106.92);
assert.equal(pos.exitPrice,undefined); // OHLC target/stop touches cannot invent a quote exit.
const observed={...pos,qty:10,exitPrice:109,exitTime:day+' 09:45:05',exitReason:'Target Achieved'};
const [closed]=engine.executeSingleSymbolBacktest('INFY',bars,null,{...config,paperObservedExits:[observed]});
assert.equal(closed.exitPrice,109);
assert.equal(closed.exitTime,day+' 09:45:05');
const trade={symbol:'INFY',date:day,side:'BUY',entryTime:day+' 09:15',exitTime:day+' 09:30',entryPrice:100,exitPrice:101,slPrice:99};
const sizing={referenceVersion:'v4',capital:100000,stocks:['INFY'],universeFilter:'top2_gap',gapCapitalMode:'per_stock',
 sizingMode:'mis_5x',compounded:true};
assert.equal(engine.scoreTrades([{...trade}],sizing)[0].qty,1250);
assert.equal(engine.selectPaperCandidates([{...trade}],{...sizing,paper:true})[0].qty,5000);
assert.equal(engine.scoreTrades([{...trade}],{...sizing,referenceVersion:'v3'})[0].qty,5000);
const indicators={s1FastEma:9,s1SlowEma:20,stPeriod:3,stMult:2,s3SarStep:.02,s3SarMax:.2};
const inputs=Array.from({length:8},(_,i)=>bar('09:15',555+i,100+i*10,102+i*10,99+i*10,101+i*10));
const sma=engine.enrichBarsWithIndicators(structuredClone(inputs),indicators);
const rma=engine.enrichBarsWithIndicators(structuredClone(inputs),{...indicators,stAtrMode:'rma'});
assert.notEqual(sma.at(-1).stLine,rma.at(-1).stLine);
console.log('Version 4 fixed stop anchoring, quote exit replay, sizing separation and RMA verified.');
