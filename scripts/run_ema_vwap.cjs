'use strict';
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const {simulateStock}=require('../core/research/ema_vwap_engine.cjs');
const round=n=>Math.round((n+Number.EPSILON)*100)/100;
function costs(t,c){
 const buy=t.qty*(t.side==='BUY'?t.entryPrice:t.exitPrice),sell=t.qty*(t.side==='BUY'?t.exitPrice:t.entryPrice),turn=buy+sell;
 const brokerage=Math.min(c.brokerageCap,buy*c.brokeragePct/100)+Math.min(c.brokerageCap,sell*c.brokeragePct/100);
 const stt=sell*.00025,sebi=turn*.000001,stamp=buy*.00003;
 const exchange=turn*(t.date>='2026-03-01'?.000030699:.0000297),ipft=turn*(t.date>='2026-03-01'?.000000001:.000001);
 const gst=(brokerage+sebi+exchange+ipft)*.18,fees=round(brokerage+stt+sebi+stamp+exchange+ipft+gst);
 const net=round(t.grossPnl-fees);
 return {...t,brokerage:round(brokerage),stt:round(stt),exchange:round(exchange),ipft:round(ipft),sebi:round(sebi),stamp:round(stamp),gst:round(gst),fees,slippage:0,netBeforeSlippage:net,net};
}
function summarize(trades){
 const sum=k=>round(trades.reduce((a,t)=>a+t[k],0));
 const win=trades.filter(t=>t.net>0),loss=trades.filter(t=>t.net<0),gains=win.reduce((s,t)=>s+t.net,0),losses=-loss.reduce((s,t)=>s+t.net,0);
 return {trades:trades.length,wins:win.length,losses:loss.length,winRate:trades.length?round(win.length/trades.length*100):0,gross:sum('grossPnl'),fees:sum('fees'),slippage:sum('slippage'),netBeforeSlippage:sum('netBeforeSlippage'),net:sum('net'),profitFactor:losses?round(gains/losses):null,expectancy:trades.length?round(sum('net')/trades.length):0};
}
function run(dataset,request,output){
 const c=JSON.parse(fs.readFileSync(request,'utf8')),coverage=JSON.parse(fs.readFileSync(path.join(dataset,'coverage.json'),'utf8'));
 c.slippageBps=0;
 const trades=[],inputs=[];let complete=0;
 for(const symbol of c.stocks){
  if(!/^[A-Z0-9&-]+$/.test(symbol))throw Error('Invalid stock symbol');
  const meta=coverage.stocks.find(x=>x.symbol===symbol);if(!meta||meta.missing_sessions.length)throw Error('Incomplete coverage for '+symbol);
  const source=fs.readFileSync(path.join(dataset,symbol+'.input.json'));
  const bars=JSON.parse(source);
  const prepared=bars.filter(b=>b.date<=c.endDate);
  // All saved pre-start candles remain indicator warmup, so date filtering cannot
  // leak future prices into EMA/VWAP. No synthetic fallback is available.
  const rows=simulateStock(symbol,prepared,c).map(t=>costs(t,c));trades.push(...rows);
  inputs.push({symbol,sha256:crypto.createHash('sha256').update(source).digest('hex'),candles:prepared.filter(b=>b.date>=c.startDate).length});
  console.log(JSON.stringify({completed:++complete,total:c.stocks.length,symbol,trades:trades.length}));
 }
 trades.sort((a,b)=>a.date.localeCompare(b.date)||a.entryTime.localeCompare(b.entryTime)||a.symbol.localeCompare(b.symbol));
 trades.forEach((t,i)=>t.id=i+1);
 const group=key=>[...new Set(trades.map(key))].sort().map(k=>({key:k,...summarize(trades.filter(t=>key(t)===k))}));
 const stocks=c.stocks.map(symbol=>({key:symbol,...summarize(trades.filter(t=>t.symbol===symbol))})),months=group(t=>t.date.slice(0,7)),days=group(t=>t.date);
 let cumulative=0;for(const d of days){cumulative=round(cumulative+d.net);d.cumulativeNet=cumulative;}
 const result={config:c,summary:summarize(trades),stocks,months,days,inputs,coverage:{start:coverage.requested_start,end:coverage.requested_end,universeSource:coverage.universe_source},engineSHA256:crypto.createHash('sha256').update(fs.readFileSync(path.join(__dirname,'../core/research/ema_vwap_engine.cjs'))).digest('hex'),generatedAt:new Date().toISOString(),trades};
 fs.writeFileSync(output+'.tmp',JSON.stringify(result));fs.renameSync(output+'.tmp',output);
}
if(require.main===module){try{run(...process.argv.slice(2));}catch(e){console.error(e.message);process.exitCode=1;}}
module.exports={costs,summarize};
