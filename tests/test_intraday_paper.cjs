const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const events={};
const ctx={document:{addEventListener(name,fn){events[name]=fn;}},setInterval(){},esc:v=>String(v??'').replaceAll('<','&lt;').replaceAll('"','&quot;'),Date,URLSearchParams};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync('dashboard/web/intraday-paper.js','utf8'),ctx);
const bars=Array.from({length:12},(_,i)=>({timestamp:1794455100000+i*180000,open:100+i,close:101+i,high:102+i,low:99+i,ema9:i>=8?100+i-.5:null,vwap:100+i/2}));
const trade={symbol:'TEST',side:'buy',entry_time:bars[9].timestamp,entry_price:110,target:110.55,exit_time:bars[10].timestamp,exit_price:111,status:'closed',chart_bars:bars};
ctx.money=value=>value==null?'—':String(value);
const orderBook=ctx.ipLedger([{...trade,id:'first'}, {...trade,symbol:'OTHER',id:'second'}],'TEST');
assert.match(orderBook,/data-ip-trade="first"/);
assert.doesNotMatch(orderBook,/OTHER/);
const historyBook=ctx.ipLedger([trade],'TEST',{history:true});
assert.match(historyBook,/data-ip-history-symbol="TEST"/);
assert.doesNotMatch(historyBook,/data-ip-trade/);
const chart=ctx.ipChart({symbol:'TEST',bars},trade,[trade]);
const candle=ctx.ipCandleReadout({...bars[11],volume:12345,day_change_pct:-1.25});
assert.match(candle,/Vol 12,345 · Day -1\.250%/);
const list=ctx.ipWatchlist(['ABC','TEST'],[{symbol:'TEST',bars:[{...bars[11],volume:12345,day_change_pct:-1.25}]}],'2026-11-12');
assert.match(list,/data-ip-symbol="ABC"/);
assert.match(list,/class="ip-down">-1\.250%/);
for(const key of ['symbol','change','volume','gap'])assert.ok(list.includes(`data-ip-sort="${key}"`));
assert.match(chart,/EMA9 − VWAP/);
assert.doesNotMatch(chart,/guides ±/);
assert.ok(chart.includes('BUY')&&chart.includes('EXIT')&&chart.includes('Target'));
assert.ok(chart.includes('polyline'));
const openTrade={...trade,status:'open',entry_time:bars[11].timestamp,entry_price:113,exit_time:null,exit_price:null};
const history=ctx.ipChart({symbol:'TEST',bars}, {...trade,chart_bars:bars.slice(0,11)}, [trade,openTrade]);
assert.match(history,/BUY OPEN/);
assert.match(history,/SELL EXIT/);
assert.match(history,/data-ip-readout="[^"]*O 111\.00[^"]*VWAP 105\.50[^"]*EMA9 110\.50[^"]*Gap \+5\.00 pts \(\+4\.739%\)/);
assert.ok(!chart.includes('NaN')&&!chart.includes('undefined'));
assert.ok(ctx.ipChart(null,null,[]).includes('No candles yet'));
assert.ok(ctx.ipChart({symbol:'<bad>',bars},null,[]).includes('&lt;bad>'));
const day='2026-11-12';
const overdue={...trade,entry_time:bars[10].timestamp,exit_time:bars[11].timestamp+3*3600000,
  exit_quote_time:bars[11].timestamp+10000,exit_price:112};
const savedBars=ctx.ipSessionBars({symbol:'TEST',bars:bars.slice(10)},null,[trade,overdue],day);
assert.equal(savedBars.length,bars.length);
const savedChart=ctx.ipChart({symbol:'TEST'},null,[trade,overdue],{bars:savedBars,history:true});
assert.equal((savedChart.match(/>BUY ENTRY<\/text>/g)||[]).length,2);
assert.equal((savedChart.match(/>SELL EXIT<\/text>/g)||[]).length,2);
assert.match(savedChart,/SELL EXIT 112\.00 at [^"]+\(quote /);
assert.match(ctx.ipChart({symbol:'TEST'},null,[],{bars:[],history:true}),/No candles were saved/);

async function checkHistorySelection(){
  const title={focus(){},scrollIntoView(){}}, plot={}, legend={};
  const nodes={
    '#ip-live':{}, '#ip-history':{}, '#ip-history-day':{},
    '#ip-history-stock':{dataset:{}}, '#ip-history-ledger':{dataset:{}},
    '#ip-history-chart h2':title,
    '#ip-history-chart':{isConnected:true,querySelector(selector){
      return {h2:title,p:legend,'.ip-history-plot':plot}[selector];
    }}
  };
  ctx.document.querySelector=selector=>nodes[selector];
  ctx.document.querySelectorAll=()=>[];
  const requests=new Map();
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  ctx.api=path=>new Promise(resolve=>requests.set(path.split('symbol=')[1],resolve));
  ctx.trade=trade;
  ctx.overdue=overdue;
  vm.runInContext(`ipTab='history'; ipData={session_day:'2026-11-14',watchlist:['OTHER','TEST'],
    trades:[trade,overdue,{...trade,symbol:'OTHER',entry_time:trade.entry_time-1000}]}; ipRender()`,ctx);
  assert.match(title.textContent,/TEST · 2026-11-12/);
  assert.match(nodes['#ip-history-ledger'].innerHTML,/data-ip-history-symbol="OTHER"/);
  const clickStock=symbol=>events.click({target:{closest(selector){
    return selector==='[data-ip-history-symbol]'?{dataset:{ipHistorySymbol:symbol}}:null;
  }}});
  await clickStock('OTHER');
  assert.match(title.textContent,/OTHER/);
  requests.get('TEST')({stock:{symbol:'TEST',bars}});
  await settle();
  assert.equal(plot.innerHTML,undefined);
  requests.get('OTHER')({stock:{symbol:'OTHER',bars}});
  await settle();
  assert.match(plot.innerHTML,/aria-label="OTHER three minute candles/);
  await clickStock('TEST');
  requests.get('TEST')({stock:{symbol:'TEST',bars}});
  await settle();
  assert.match(plot.innerHTML,/aria-label="TEST three minute candles/);
  assert.equal((plot.innerHTML.match(/>SELL EXIT<\/text>/g)||[]).length,2);
}
checkHistorySelection().then(()=>console.log('Intraday paper chart and History stock selection passed.'))
  .catch(error=>{console.error(error);process.exitCode=1;});
