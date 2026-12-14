'use strict';
const assert=require('node:assert/strict');
const {executeSingleSymbolBacktest}=require('../core/research/intraday2_engine.cjs');
const day='2026-12-08';
const cfg={strategy:'open_volatile',fromDate:day,toDate:day,entryStartMins:555,entryEndMins:780,
  timeframeMins:15,maxTradesPerDay:1,slippagePct:0,s5TargetPct:1,s5ReverseSecs:30,exitMode:'wick_touch'};
const prior={date:'2026-12-07',time:'15:15',mins:915,open:100,high:100,low:100,close:100};
const bar=(time,mins,open,high,low,close)=>({date:day,time,mins,open,high,low,close});
const run=(bars,settings={},side='BUY')=>executeSingleSymbolBacktest('TEST',[prior,...bars],
  {[day]:{TEST:{mins:555,side}}},{...cfg,...settings});
let trades=run([bar('09:15',555,101,103,99,100),bar('09:30',570,100,100,99,99)]);
assert.equal(trades.length,1);
assert.equal(trades[0].entryTime,day+' 09:15');
assert.equal(trades[0].exitTime,day+' 09:30');
assert.equal(trades[0].exitReason,'Target Achieved'); // Reference gives target priority on ambiguous OHLC.
trades=run([bar('09:15',555,99,101,98.5,100),bar('09:30',570,100,100,99,99)],{},'SELL');
assert.equal(trades[0].exitReason,'Reverse Above Entry (30s SL)');
assert.equal(trades[0].exitPrice,100);
trades=run([bar('09:15',555,101,101,100,100),bar('09:30',570,100,100,99,99)],{s5ReverseSecs:901});
assert.equal(trades.length,0); // The historical model cannot time multi-bar adversity.
assert.throws(()=>run([bar('09:15',555,101,101,100,100)],{paper:true}),/observed quotes/);
console.log('Open Volatile reference historical entries, exit priority and duration approximation verified.');
const fixed={s5SlMode:'fixed_pct',s5SlPct:.25,s5TargetPct:.7};
trades=run([bar('09:15',555,101,110,90,100),bar('09:30',570,100,100,99,99)],fixed);
assert.equal(trades[0].exitReason,'Stop Loss Hit');
assert.equal(trades[0].slPrice,101*(1-.25/100));
assert.equal(trades[0].exitPrice,trades[0].slPrice);
trades=run([bar('09:15',555,101,101.5,100.9,101),bar('09:30',570,100,100,99,99)],fixed);
assert.equal(trades[0].exitPrice,100); // Adverse opening gap fills beyond the threshold.
