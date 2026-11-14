'use strict';
const ipRuleFields = ['min_gap_pct','stop_spread_pct','target_pct'];
let ipData=null, ipSymbol='', ipTrade='', ipBusy=false, ipHoveredTime=null;
let ipLogRequest=null;
let ipTab='live', ipOrderStock='', ipHistoryStock='', ipHistoryDay='';
let ipHistoryHover=null, ipHistoryChartSymbol='';
const ipHistoryCharts=new WeakMap();
let ipWatchSort={key:'symbol', direction:1};
const ipWatchColumns=[['symbol','Stock'],['change','Day %'],['volume','Day volume'],['gap','Gap %']];
const ipVolume=new Intl.NumberFormat('en-IN',{maximumFractionDigits:0});
const ipDateFormat=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Kolkata'});
const ipTradeDay=trade=>trade.day||ipDateFormat.format(trade.entry_time);
const ipDecisionLabels={
  entered:'Entered', position_open:'Position already open', entries_paused:'Entries paused',
  before_entry_start:'Before the 09:30 entry start', entry_cutoff:'Entry cutoff passed', no_closed_candle:'Previous candle unavailable',
  history_gap:'Incomplete session history', late_first_tick:'First tick outside the 5-second window',
  stale_tick:'Trade tick too old on arrival', future_tick:'Trade timestamp ahead of server time',
  invalid_price:'Invalid quote price', no_fresh_tick:'No fresh trade tick in the entry window',
  incomplete_candle:'Previous candle incomplete', indicators_unavailable:'EMA9 or VWAP unavailable',
  zero_body:'Candle body is zero', gap_below_minimum:'EMA9–VWAP gap below minimum',
  body_below_minimum:'Less than 60% of body on signal side', close_unconfirmed:'Close did not confirm signal',
  insufficient_capital:'Insufficient capital', slots_full:'All five slots filled',
  quote_expired_before_ranking:'Quote expired before ranking', feed_interrupted:'Feed interrupted before ranking',
  ranking_data_unavailable:'Day volume or previous close unavailable',
  outside_top_ten_volume:'Outside top 10 by volume',
  outside_top_five_day_change:'Outside top 5 by day change',
  qualified:'Qualified'
};
function intradayPaperView(){
  setTimeout(ipLoad,0);
  return '<div class="ip-page">' + heading('Intraday papertrade','Nifty 50 · 3-minute EMA9 / VWAP · simulated trades', '', 'LIVE DATA / PAPER TRADES')+
    `<nav class="actions ip-tabs" aria-label="Papertrade views">
      <button type="button" class="button" data-ip-tab="live">Live</button>
      <button type="button" class="button" data-ip-tab="history">History</button>
    </nav><div id="ip-error" class="form-error" role="alert"></div><div id="ip-live"><section class="panel"><div class="panel-body"><div class="actions"><button class="button primary" data-ip="start">Enable daily scanner</button><button class="button" data-ip="pause">Pause / resume entries</button><button class="button" data-ip="stop">Disable scanner</button><button class="button" data-ip="export">Export trades CSV</button></div><p id="ip-status" role="status">Loading connection…</p><p>₹1 lakh shared capital · 5× leverage · ₹5 lakh maximum exposure · 5 open positions · one per stock. Chart 09:15–15:30 · Entries from 09:30 · Square-off 14:45 IST.</p></div></section>
    <details class="panel ip-settings-panel"><summary>Strategy & session settings</summary><div class="panel-body"><p>Completed 3m candles only. EMA9 uses regular closes and a session SMA9 seed. VWAP resets at 09:15 and uses typical price × volume. Candle-body tests exclude wicks; zero-body candles cannot qualify. Regular OR Heikin-Ashi close confirms the signal.</p><p>The body threshold is 60%, and at each new candle the scanner takes the top 10 qualifying stocks by day volume, then the top five by day change, then ranks those five by EMA9–VWAP gap. Each entry uses a fresh quote after ranking. Changes apply immediately to the scanner and to open paper positions. The target is checked on fresh ticks and the spread stop on the next completed candle.</p><p>Live feed updates are sampled: candle opens and fills are observations, not guaranteed exchange execution prices. Completed minute history repairs candle gaps. Missing coverage blocks entries. Costs are estimates using the existing Upstox Plus model; actual account charges may differ.</p><form id="ip-settings" class="toolbar">
      <label class="field">Minimum gap (%)<input type="number" name="min_gap_pct" min="0" max="10" step="any" required></label>
      <label class="field">Adverse spread stop (%)<input type="number" name="stop_spread_pct" min="0" max="100" step="any" required></label>
      <label class="field">Target (%)<input type="number" name="target_pct" min="0.00001" max="20" step="any" required></label><button class="button" type="submit">Save scanner settings</button></form></div></details>
    <details id="ip-entry-log" class="panel ip-settings-panel">
      <summary>Entry decision log</summary>
      <div class="panel-body"><label class="field">Session date (IST)<input type="date" id="ip-decision-day"></label>
      <p id="ip-decision-status" role="status"></p></div>
      <div id="ip-decision-rows" class="table-wrap" style="max-height:360px;overflow:auto"></div>
    </details><div id="ip-content"></div>
    <section class="panel"><div class="panel-head"><h2>Paper order book</h2><select id="ip-order-stock" aria-label="Filter order book by stock"><option value="">All stocks</option></select></div>
      <div id="ip-live-ledger" class="table-wrap"></div></section>
    </div><section id="ip-history" class="panel" hidden>
      <div class="panel-head"><h2>Paper trade history</h2><div class="actions">
        <label for="ip-history-day">Session date (IST)</label><input type="date" id="ip-history-day">
        <select id="ip-history-stock" aria-label="Filter history by stock"><option value="">All stocks</option></select>
      </div></div>
      <div id="ip-history-chart" class="ip-chart"><div class="panel-head"><div>
        <h2 tabindex="-1">Session chart</h2><p></p>
      </div></div><div class="ip-history-plot"></div></div>
      <div id="ip-history-ledger" class="table-wrap"></div>
    </section></div>`;
}
async function ipLoad(){
  if(ipBusy||currentView!=='intraday-paper')return;
  ipBusy=true;
  try{ipData=await api('intraday-paper');if(currentView!=='intraday-paper')return;ipRender();document.querySelector('#ip-error').textContent='';}
  catch(e){const el=document.querySelector('#ip-error');if(el)el.textContent=e.message==='Not Found'?'The intraday paper backend is not deployed on this server yet. Update the backend to enable the scanner.':e.message;}
  finally{ipBusy=false;}
}
function ipTime(ts){return ts?new Date(ts).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'—';}
function ipRender(){
  const d=ipData, allTrades=d.trades||[], today=d.session_day||ipDateFormat.format(new Date());
  const live=document.querySelector('#ip-live'), history=document.querySelector('#ip-history');
  live.hidden=ipTab!=='live';
  history.hidden=ipTab!=='history';
  for(const button of document.querySelectorAll('[data-ip-tab]')){
    const selected=button.dataset.ipTab===ipTab;
    button.classList.toggle('primary',selected);
    button.setAttribute('aria-pressed',String(selected));
  }
  if(ipTab==='history'){
    if(!ipHistoryDay){
      const latest=allTrades.reduce((last,trade)=>!last||trade.entry_time>last.entry_time?trade:last,null);
      ipHistoryDay=latest?ipTradeDay(latest):today;
      ipHistoryChartSymbol=latest?.symbol||'';
    }
    ipRenderHistory(allTrades,today);
    return;
  }
  const trades=allTrades.filter(trade=>ipTradeDay(trade)===today||trade.status==='open');
  const stocks=(d.stocks||[]).map(stock=>({
    ...stock,bars:stock.bars.filter(bar=>ipDateFormat.format(bar.timestamp)===today)
  }));
  const watchlist=d.watchlist||stocks.map(stock=>stock.symbol);
  const open=trades.filter(t=>t.status==='open');
  const form=document.querySelector('#ip-settings');
  if(form&&!form.dataset.dirty){for(const key of ipRuleFields)form.elements[key].value=d.config[key]??'';}
  if(!ipSymbol)ipSymbol=open[0]?.symbol||watchlist[0]||'';
  const fresh=stocks.filter(s=>s.last_tick&&Date.now()-s.last_tick<15000).length;
  document.querySelector('#ip-status').textContent=`${d.running?'RUNNING':'STOPPED'} · ${d.message} · ${d.paused?'Entries paused':'Entries enabled'} · ${fresh}/${stocks.length} stocks with recent ticks${d.token_saved?'':' · Save an Upstox market-data access token in Settings'}`;
  if(d.feed?.received_at)document.querySelector('#ip-status').textContent+=` · NSE ${d.feed.market_status||'unknown'} · ${d.feed.quote_updates} quote updates · Feed received ${ipTime(d.feed.received_at)}`;
  document.querySelectorAll('[data-ip="start"]').forEach(b=>b.disabled=d.scheduled&&d.running);
  document.querySelectorAll('[data-ip="stop"]').forEach(b=>b.disabled=!d.scheduled&&!d.running);
  if(d.scheduled)document.querySelector('#ip-status').textContent+=' · Daily schedule enabled';
  document.querySelector('#ip-status').textContent+=` · Gap ${d.config.min_gap_pct}% · Adverse spread stop ${d.config.stop_spread_pct}% · Target ${d.config.target_pct}%`;
  const stock=stocks.find(s=>s.symbol===ipSymbol)||{symbol:ipSymbol,bars:[]};
  const selected=trades.find(t=>t.id===ipTrade&&ipTradeDay(t)===today);
  const chartBars=ipSessionBars(stock,selected,trades);
  const realized=trades.reduce((n,t)=>n+(t.net_pnl||0),0), unrealized=open.reduce((n,t)=>n+(t.unrealized_pnl||0),0);
  const content=document.querySelector('#ip-content');
  const watchScroll=content.querySelector('.ip-signals .table-wrap')?.scrollTop||0;
  content.innerHTML=`<div class="stats">${stat('Open positions',open.length,'Maximum 5 · one per stock')}${stat('Realized net P/L',money(realized),'After estimated charges',realized>0)}${stat('Unrealized gross P/L',money(unrealized),'Last observed prices; may be stale',unrealized>0)}${stat('Estimated charges',money(trades.reduce((n,t)=>n+(t.charges||0),0)),'Upstox Plus model')}</div>
    <div class="ip-layout"><section class="panel ip-chart"><div class="panel-head"><div><h2>${esc(ipSymbol||'Select a stock')}</h2><p>${esc(stock?.message||'Waiting for live data')} · ${ipChartLegend(chartBars)}</p></div><select id="ip-stock" aria-label="Chart stock">${watchlist.map(symbol=>`<option ${symbol===ipSymbol?'selected':''}>${esc(symbol)}</option>`).join('')}</select></div>${ipChart(stock,selected,trades,{bars:chartBars})}<div class="panel-body">${selected?`<strong>${esc(selected.side.toUpperCase())} ${esc(selected.symbol)}</strong> · ${esc(selected.reason)}<br>Signal ${ipTime(selected.signal_time)} · Entry ${ipTime(selected.entry_time)}${selected.exit_reason?` · Exit: ${esc(selected.exit_reason)}`:''}`:'Move over a candle to see its values and fills. Indicators are available after the candle closes.'}</div></section>
    <section class="panel ip-signals"><div class="panel-head"><h2>Nifty 50 watchlist</h2><span class="badge">${watchlist.length}</span></div><div class="table-wrap">${ipWatchlist(watchlist,stocks,today)}</div></section></div>
    `;
  content.querySelector('.ip-signals .table-wrap').scrollTop=watchScroll;
  ipOrderStock=ipStockFilter('#ip-order-stock',[...stocks.map(stock=>stock.symbol),...trades.map(trade=>trade.symbol)],ipOrderStock);
  document.querySelector('#ip-live-ledger').innerHTML=ipLedger(trades,ipOrderStock);
}
function ipWatchlist(symbols,stocks,today){
  const bySymbol=new Map(stocks.map(stock=>[stock.symbol,stock]));
  const rows=symbols.map(symbol=>{
    const stock=bySymbol.get(symbol);
    const bar=stock?.bars.at(-1);
    const todaysQuote=stock?.feed_trade_time&&ipDateFormat.format(stock.feed_trade_time)===today;
    const change=todaysQuote&&stock.previous_close
      ?(stock.feed_price/stock.previous_close-1)*100 : bar?.day_change_pct;
    const volume=todaysQuote ? stock.day_volume : bar&&stock.bars.reduce((total,candle)=>total+candle.volume,0);
    const gap=ipSpread(stock?.bars.findLast(candle=>ipSpread(candle))||{})?.pct;
    return {symbol,change,volume,gap};
  });
  const {key,direction}=ipWatchSort;
  rows.sort((a,b)=>{
    const left=a[key],right=b[key];
    if(left==null||right==null)return left==null?(right==null?a.symbol.localeCompare(b.symbol):1):-1;
    return (typeof left==='string'?left.localeCompare(right):left-right)*direction||a.symbol.localeCompare(b.symbol);
  });
  const headers=ipWatchColumns.map(([column,label])=>{
    const order=column===key?(direction===1?'ascending':'descending'):'none';
    return `<th aria-sort="${order}"><button type="button" data-ip-sort="${column}">${label}${column===key?(direction===1?' ↑':' ↓'):''}</button></th>`;
  }).join('');
  return `<table class="ip-watch-table"><thead><tr>${headers}</tr></thead><tbody>${rows.map(row=>`
    <tr class="${row.symbol===ipSymbol?'ip-watch-selected':''}"><td><button type="button" data-ip-symbol="${esc(row.symbol)}">${esc(row.symbol)}</button></td>
    <td class="${row.change>0?'ip-up':row.change<0?'ip-down':''}">${ipSpreadLabel(row.change,'%')}</td>
    <td>${row.volume==null?'—':ipVolume.format(row.volume)}</td><td>${ipSpreadLabel(row.gap,'%')}</td></tr>`).join('')}</tbody></table>`;
}
function ipRenderHistory(trades,today){
  const day=ipHistoryDay;
  document.querySelector('#ip-history-day').value=day;
  const rows=trades.filter(trade=>ipTradeDay(trade)===day);
  const symbols=[...new Set(rows.map(trade=>trade.symbol))];
  ipHistoryStock=ipStockFilter('#ip-history-stock',[...(ipData.watchlist||[]),...symbols],ipHistoryStock);
  const symbol=ipHistoryStock||(symbols.includes(ipHistoryChartSymbol)?ipHistoryChartSymbol:symbols.at(-1))||'';
  const ledger=document.querySelector('#ip-history-ledger');
  const markup=ipLedger(rows,ipHistoryStock,{history:true});
  if(ledger.dataset.markup!==markup){
    ledger.innerHTML=markup;
    ledger.dataset.markup=markup;
  }
  const container=document.querySelector('#ip-history-chart');
  const title=container.querySelector('h2'), legend=container.querySelector('p');
  const plot=container.querySelector('.ip-history-plot');
  const account=typeof accountGeneration==='undefined'?0:accountGeneration;
  const key=account+'|'+day+'|'+symbol;
  let view=ipHistoryCharts.get(container);
  if(view?.key!==key){
    view={key,stock:null,request:null,loadedAt:0};
    ipHistoryCharts.set(container,view);
    title.textContent=symbol?`${symbol} · ${day}`:'Session chart';
    legend.textContent='';
    plot.textContent=symbol?'Loading saved chart…':'Select a stock from the trade table or stock filter.';
  }
  if(!symbol)return;
  const fills=rows.filter(trade=>trade.symbol===symbol);
  const fillKey=JSON.stringify(fills.map(t=>[t.id,t.status,t.entry_time,t.entry_price,t.exit_time,t.exit_price,t.exit_quote_time]));
  view.draw=()=>{
    if(view.drawnStock===view.stock&&view.drawnFills===fillKey)return;
    const stock=view.stock||{symbol,bars:[]};
    const bars=ipSessionBars(stock,null,fills,day);
    legend.innerHTML=bars.length?ipChartLegend(bars):'';
    plot.innerHTML=ipChart(stock,null,fills,{bars,history:true,hoveredTime:ipHistoryHover});
    view.drawnStock=view.stock;
    view.drawnFills=fillKey;
  };
  if(view.loadedAt)view.draw();
  if(view.request||(view.loadedAt&&(day!==today||Date.now()-view.loadedAt<15000)))return;
  view.request=ipLoadHistoryChart(container,view,day,symbol);
}
async function ipLoadHistoryChart(container,view,day,symbol){
  try{
    const result=await api('intraday-paper/chart-history?'+new URLSearchParams({day,symbol}));
    if(!container.isConnected||ipHistoryCharts.get(container)!==view)return;
    view.stock=result.stock;
    view.loadedAt=Date.now();
    view.draw();
  }catch(error){
    if(container.isConnected&&ipHistoryCharts.get(container)===view&&!view.loadedAt){
      container.querySelector('.ip-history-plot').textContent=error.message;
    }
  }finally{view.request=null;}
}
function ipStockFilter(selector,symbols,selected){
  const select=document.querySelector(selector);
  const choices=[...new Set(symbols)].sort();
  const key=choices.join('|');
  if(select.dataset.choices!==key){
    select.innerHTML='<option value="">All stocks</option>'+choices.map(symbol=>`<option value="${esc(symbol)}">${esc(symbol)}</option>`).join('');
    select.dataset.choices=key;
  }
  const value=choices.includes(selected)?selected:'';
  if(select.value!==value)select.value=value;
  return value;
}
function ipPnlCell(value,detail=''){
  const tone=value>0?' ip-up':value<0?' ip-down':'';
  return `<td class="ip-pnl${tone}">${money(value)}${detail}</td>`;
}
function ipLedger(trades,symbol,{history=false}={}){
  return `<table><thead><tr>${['Stock','Side','Qty','Entry time','Entry price','Reason','Target','Status','Exit time','Exit price','Gross P/L','Charges','Net P/L','Exit reason'].map(x=>`<th>${x}</th>`).join('')}</tr></thead><tbody>${trades.filter(t=>!symbol||t.symbol===symbol).toReversed().map(t=>{
    const chartLink=history?`data-ip-history-symbol="${esc(t.symbol)}"`:`data-ip-trade="${esc(t.id)}"`;
    return `<tr><td><button type="button" class="button small" ${chartLink}>${esc(t.symbol)}</button><small>${esc(t.name)}</small></td><td>${esc(t.side.toUpperCase())}</td><td>${t.qty}</td><td>${ipTime(t.entry_time)}</td><td>${money(t.entry_price)}</td><td class="ip-reason">${esc(t.reason)}</td><td>${money(t.target)}</td><td>${esc(t.status)}</td><td>${ipTime(t.exit_time)}</td><td>${money(t.exit_price)}${t.exit_quote_time!=null?`<small>Quote ${ipTime(t.exit_quote_time)}</small>`:''}</td>${ipPnlCell(t.status==='open'?t.unrealized_pnl:t.gross_pnl,t.status==='open'?`<small>Mark ${ipTime(t.mark_time)}</small>`:'')}<td>${money(t.charges)}</td>${ipPnlCell(t.net_pnl)}<td>${esc(t.exit_reason||'—')}</td></tr>`;
  }).join('')||'<tr><td colspan="14">No paper trades for this selection.</td></tr>'}</tbody></table>`;
}

function ipSpread(bar){
  if(bar.ema9==null||!bar.vwap)return null;
  const points=bar.ema9-bar.vwap;
  return {points,pct:100*points/bar.vwap};
}
function ipSpreadLabel(value,unit){
  return value==null?'—':(value>0?'+':'')+value.toFixed(unit==='%'?3:2)+unit;
}
function ipSessionBars(stock,trade,trades,day=trade?.status==='closed'?ipTradeDay(trade):null){
  if(!day)return stock?.bars||[];
  const symbol=trade?.symbol||stock?.symbol;
  const bars=new Map();
  const add=bar=>{
    if(ipDateFormat.format(bar.timestamp)!==day)return;
    const previous=bars.get(bar.timestamp);
    bars.set(bar.timestamp,bar.day_change_pct==null&&previous?.day_change_pct!=null
      ?{...bar,day_change_pct:previous.day_change_pct}:bar);
  };
  for(const fill of trades){
    if(fill.symbol===symbol&&ipTradeDay(fill)===day){
      for(const bar of fill.chart_bars||[])add(bar);
    }
  }
  for(const bar of stock?.bars||[])add(bar);
  return [...bars.values()].sort((a,b)=>a.timestamp-b.timestamp);
}
function ipChartLegend(bars){
  const ema=bars.findLast(bar=>bar.ema9!=null)?.ema9;
  const vwap=bars.findLast(bar=>bar.vwap!=null)?.vwap;
  const emaLabel=ema!=null?`EMA9 ${ema.toFixed(2)}`:'EMA9 warming up (9 closed candles needed)';
  const vwapLabel=vwap!=null?`VWAP ${vwap.toFixed(2)}`:'VWAP waiting for volume';
  return `3m candles · <span style="color:#167ac6">${emaLabel}</span> · <span style="color:#d18a00">${vwapLabel}</span>`;
}
function ipCandleReadout(bar){
  const spread=ipSpread(bar);
  const price=value=>value==null?'—':value.toFixed(2);
  return `${ipTime(bar.timestamp)} IST · O ${price(bar.open)} · H ${price(bar.high)} · L ${price(bar.low)} · C ${price(bar.close)} · VWAP ${price(bar.vwap)} · EMA9 ${price(bar.ema9)} · Gap ${ipSpreadLabel(spread?.points,' pts')} (${ipSpreadLabel(spread?.pct,'%')}) · Vol ${bar.volume==null?'—':ipVolume.format(bar.volume)} · Day ${ipSpreadLabel(bar.day_change_pct,'%')}`;
}
function ipChart(stock,trade,trades,{bars=ipSessionBars(stock,trade,trades),history=false,hoveredTime=ipHoveredTime}={}){
  if(!bars.length)return `<div class="panel-body" style="min-height:360px">${history?'No candles were saved for this stock on this date.':'No candles yet. Start the scanner during market hours to load today’s history and live feed.'}</div>`;
  const rows=bars.slice(-125), W=1000,H=360,L=16,R=78,T=20,B=35, w=W-L-R,h=H-T-B;
  const markers=rows.map(()=>[]);
  for(const fill of trades){
    if(fill.symbol!==(trade?.symbol||stock?.symbol))continue;
    const entrySide=fill.side.toUpperCase();
    const exitSide=entrySide==='BUY'?'SELL':'BUY';
    const events=[
      [fill.entry_time,fill.entry_price,entrySide,fill.status==='open'?'OPEN':'ENTRY'],
      [fill.exit_time,fill.exit_price,exitSide,'EXIT',fill.exit_quote_time]
    ];
    const candleIndex=timestamp=>rows.findIndex(bar=>timestamp>=bar.timestamp&&timestamp<bar.timestamp+180000);
    for(const [timestamp,price,side,action,quoteTime] of events){
      if(timestamp==null||price==null)continue;
      let index=candleIndex(timestamp);
      if(index<0&&quoteTime!=null)index=candleIndex(quoteTime);
      if(index>=0)markers[index].push({timestamp,price,side,label:side+' '+action,quoteTime});
    }
  }
  const values=rows.flatMap(b=>[b.low,b.high,b.ema9,b.vwap]).filter(x=>x!=null);
  values.push(...markers.flat().map(marker=>marker.price));
  if(trade)values.push(trade.entry_price,trade.target,...(trade.exit_price?[trade.exit_price]:[]));
  const lo=Math.min(...values),hi=Math.max(...values), pad=Math.max((hi-lo)*.08,lo*.0005),min=lo-pad,max=hi+pad;
  const columns=rows.length+2;
  const x=i=>L+(i+.5)*w/columns, y=p=>T+(max-p)/(max-min)*h;
  let svg=`<svg class="ip-candles" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(stock?.symbol||trade?.symbol)} three minute candles with EMA9, VWAP and trade markers"><rect width="100%" height="100%" fill="transparent"/>`;
  for(let i=0;i<5;i++){const p=min+(max-min)*i/4;svg+=`<line x1="${L}" x2="${W-R}" y1="${y(p)}" y2="${y(p)}" stroke="currentColor" opacity=".1"/><text x="${W-R+7}" y="${y(p)+4}" fill="currentColor" font-size="11">${p.toFixed(2)}</text>`;}
  rows.forEach((b,i)=>{const color=b.close>=b.open?'#16876e':'#db5454',bw=Math.max(2,w/columns*.62);svg+=`<g><title>${ipTime(b.timestamp)} | O ${b.open} H ${b.high} L ${b.low} C ${b.close} | EMA9 ${b.ema9??'warming'} | VWAP ${b.vwap??'pending'} | EMA9 − VWAP ${ipSpreadLabel(ipSpread(b)?.points,' pts')} / ${ipSpreadLabel(ipSpread(b)?.pct,'%')}</title><line x1="${x(i)}" x2="${x(i)}" y1="${y(b.high)}" y2="${y(b.low)}" stroke="${color}"/><rect x="${x(i)-bw/2}" y="${y(Math.max(b.open,b.close))}" width="${bw}" height="${Math.max(1,Math.abs(y(b.open)-y(b.close)))}" fill="${color}"/></g>`;if(i%Math.max(1,Math.floor(rows.length/7))===0)svg+=`<text x="${x(i)}" y="${H-10}" text-anchor="middle" fill="currentColor" font-size="11">${new Date(b.timestamp).toLocaleTimeString('en-GB',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit'})}</text>`;});
  for(const [key,color,dash] of [['vwap','#d18a00',''],['ema9','#167ac6','5 3']]){
    const points=rows.flatMap((bar,i)=>bar[key]!=null?[[x(i),y(bar[key])]]:[]);
    const last=points.at(-1);
    if(points.length>1){
      svg+=`<polyline points="${points.join(' ')}" fill="none" stroke="${color}" stroke-width="2" stroke-dasharray="${dash}"/>`;
    }
    if(last){
      svg+=`<circle cx="${last[0]}" cy="${last[1]}" r="${key==='ema9'?3:4}" fill="${color}"/>`;
    }
  }
  if(trade){for(const [price,label,color] of [[trade.entry_price,'Entry','#7f63c5'],[trade.target,'Target','#16876e']])svg+=`<line x1="${L}" x2="${W-R}" y1="${y(price)}" y2="${y(price)}" stroke="${color}" stroke-dasharray="5 5"/><text x="${L+5}" y="${y(price)-5}" fill="${color}" font-size="12">${label} ${price.toFixed(2)}</text>`;}
  markers.forEach((events,index)=>{
    for(const {price,label,side} of events){
      const color=side==='BUY'?'#16876e':'#db5454';
      const offset=side==='BUY'?-12:17;
      svg+=`<circle cx="${x(index)}" cy="${y(price)}" r="5" fill="${color}"/><text x="${x(index)}" y="${y(price)+offset}" font-size="10" text-anchor="middle" fill="currentColor">${label}</text>`;
    }
  });
  const hovered=rows.findIndex(bar=>bar.timestamp===hoveredTime);
  const columnWidth=w/columns;
  const details=rows.map((bar,index)=>esc([
    ipCandleReadout(bar),
    ...markers[index].map(fill=>`${fill.label} ${fill.price.toFixed(2)} at ${ipTime(fill.timestamp)}${fill.quoteTime!=null?` (quote ${ipTime(fill.quoteTime)})`:''}`)
  ].join(' · ')));
  svg+=`<line class="ip-crosshair" x1="${x(hovered)}" x2="${x(hovered)}" y1="${T}" y2="${H-B}" stroke="currentColor" opacity="${hovered<0?0:.4}" stroke-dasharray="4 3" pointer-events="none"/>`;
  rows.forEach((bar,index)=>{
    svg+=`<rect data-ip-candle="${bar.timestamp}" data-ip-x="${x(index)}" data-ip-readout="${details[index]}" x="${L+index*columnWidth}" y="${T}" width="${columnWidth}" height="${h}" fill="transparent"/>`;
  });
  return `<output class="ip-candle-readout" aria-live="off">${details[hovered<0?rows.length-1:hovered]}</output>${svg}</svg>`;
}
function ipInspectCandle(event){
  const candle=event.target.closest('[data-ip-candle]');
  if(!candle)return;
  if(candle.closest('#ip-history-chart'))ipHistoryHover=Number(candle.dataset.ipCandle);
  else ipHoveredTime=Number(candle.dataset.ipCandle);
  const chart=candle.closest('.ip-candles');
  chart.previousElementSibling.textContent=candle.dataset.ipReadout;
  const crosshair=chart.querySelector('.ip-crosshair');
  crosshair.setAttribute('x1',candle.dataset.ipX);
  crosshair.setAttribute('x2',candle.dataset.ipX);
  crosshair.setAttribute('opacity','.4');
}
document.addEventListener('pointerover',ipInspectCandle);
document.addEventListener('click',async e=>{
  const sort=e.target.closest('[data-ip-sort]');
  if(sort&&ipData){
    const key=sort.dataset.ipSort;
    ipWatchSort={key,direction:ipWatchSort.key===key?-ipWatchSort.direction:key==='symbol'?1:-1};
    ipRender();
    return;
  }
  const watch=e.target.closest('[data-ip-symbol]');
  if(watch&&ipData){ipSymbol=watch.dataset.ipSymbol;ipTrade='';ipHoveredTime=null;ipRender();ipLoadLog();return;}
  const tab=e.target.closest('[data-ip-tab]');
  if(tab&&ipData){ipTab=tab.dataset.ipTab;ipRender();return;}
  const historyStock=e.target.closest('[data-ip-history-symbol]');
  if(historyStock&&ipData){
    ipHistoryChartSymbol=historyStock.dataset.ipHistorySymbol;
    ipHistoryHover=null;
    ipRender();
    const title=document.querySelector('#ip-history-chart h2');
    title.focus({preventScroll:true});
    title.scrollIntoView({block:'nearest'});
    return;
  }
  const picked=e.target.closest('[data-ip-trade]');if(picked&&ipData){ipTrade=picked.dataset.ipTrade;ipSymbol=ipData.trades.find(t=>t.id===ipTrade).symbol;ipHoveredTime=null;ipRender();ipLoadLog();return;}
  const button=e.target.closest('[data-ip]');if(!button)return;
  const action=button.dataset.ip;
  if(action==='export'){
    const keys=['symbol','name','side','qty','entry_time','entry_price','reason','target','status','exit_time','exit_price','gross_pnl','charges','net_pnl','exit_reason'];
    const csv=[keys,...(ipData?.trades||[]).map(t=>keys.map(k=>k.endsWith('_time')?ipTime(t[k]):t[k]??''))].map(row=>row.map(v=>'"'+String(v).replace(/^[=+@-]/,"'$&").replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv'})),a=document.createElement('a');a.href=url;a.download='intraday-paper-trades.csv';a.click();URL.revokeObjectURL(url);return;
  }
  button.disabled=true;
  try{ipData=await api('intraday-paper/'+action,'POST',{});if(currentView==='intraday-paper')ipRender();}
  catch(error){const el=document.querySelector('#ip-error');if(el)el.textContent=error.message;}
  finally{button.disabled=false;}
});
document.addEventListener('change',e=>{if(e.target.id==='ip-stock'){ipSymbol=e.target.value;ipTrade='';ipHoveredTime=null;ipRender();ipLoadLog();}if(e.target.id==='ip-decision-day')ipLoadLog();
  if(e.target.id==='ip-order-stock'){ipOrderStock=e.target.value;ipRender();}
  if(e.target.id==='ip-history-stock'){ipHistoryStock=e.target.value;ipHistoryChartSymbol=ipHistoryStock;ipHistoryHover=null;ipRender();}
  if(e.target.id==='ip-history-day'&&e.target.value){ipHistoryDay=e.target.value;ipHistoryHover=null;ipRender();}});
document.addEventListener('input',e=>{
  const form=e.target.closest('#ip-settings');
  if(form)form.dataset.dirty='true';
});
document.addEventListener('submit',async e=>{
  const form=e.target;
  if(form.id!=='ip-settings')return;
  e.preventDefault();
  if(!ipData)return;
  const config={...ipData.config};
  for(const key of ipRuleFields){
    const input=form.elements[key];
    config[key]=input.type==='number'?input.valueAsNumber:input.value;
  }
  try{
    ipData=await api('intraday-paper/config','PUT',config);
    delete form.dataset.dirty;
    ipRender();
  }catch(error){document.querySelector('#ip-error').textContent=error.message;}
});
async function ipLoadLog(){
  const panel=document.querySelector('#ip-entry-log');
  if(ipTab!=='live'||!panel?.open||!ipSymbol)return;
  const input=panel.querySelector('#ip-decision-day');
  if(!input.value)input.value=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Kolkata'}).format(new Date());
  const symbol=ipSymbol, day=input.value;
  const params=new URLSearchParams({symbol,day});
  const request=params.toString();
  if(ipLogRequest===request)return;
  ipLogRequest=request;
  const status=panel.querySelector('#ip-decision-status');
  const table=panel.querySelector('#ip-decision-rows');
  if(table.dataset.request!==request){
    status.textContent=`Loading ${symbol} decisions…`;
    table.innerHTML='';
  }
  try{
    const {rows}=await api('intraday-paper/decisions?'+request);
    if(ipSymbol!==symbol||input.value!==day||!panel.isConnected)return;
    table.dataset.request=request;
    status.textContent=rows.length?`${symbol} · ${rows.length} entry windows · Values recorded at decision time`:
      `No recorded decisions for ${symbol} on ${day}.`;
    table.innerHTML=rows.length?`<table><thead><tr>
      <th>Entry window (IST)</th><th>Decision</th><th>Trade tick (IST)</th><th>Timing</th><th>Signal candle and checks</th>
      </tr></thead><tbody>${rows.map(ipDecisionRow).join('')}</tbody></table>`:'';
  }catch(error){
    if(ipSymbol===symbol&&input.value===day)status.textContent=error.message;
  }finally{
    if(ipLogRequest===request)ipLogRequest=null;
  }
}
function ipDecisionRow(row){
  const timing=row.quote_time==null?'—':
    `${(row.boundary_delay_ms/1000).toFixed(3)}s after open · ${(row.quote_age_ms/1000).toFixed(3)}s quote age`;
  const signal=ipDecisionLabels[row.signal_result]||row.signal_result;
  const details=row.signal_candle?ipCandleReadout(row.signal_candle):'Previous candle unavailable at decision time';
  const checks=[signal,`minimum gap ${row.min_gap_pct}%`,row.history_ready?'coverage ready':'coverage incomplete'];
  if(row.day_volume!=null)checks.push(`day volume ${ipVolume.format(row.day_volume)}`);
  if(row.day_change_pct!=null)checks.push(`day change ${ipSpreadLabel(row.day_change_pct,'%')}`);
  if(row.volume_rank!=null)checks.push(`volume rank ${row.volume_rank}`);
  if(row.day_change_rank!=null)checks.push(`day change rank ${row.day_change_rank}`);
  if(row.gap_rank!=null)checks.push(`gap rank ${row.gap_rank}`);
  if(row.slot_budget!=null)checks.push(`slot budget ${money(row.slot_budget)}`);
  if(row.ranked_at!=null)checks.push(`ranked at ${ipTime(row.ranked_at)} IST`);
  if(row.body_fraction!=null)checks.push(`body ${(row.body_fraction*100).toFixed(1)}%`);
  return `<tr><td>${ipTime(row.entry_boundary)}</td><td>${esc(ipDecisionLabels[row.reason]||row.reason)}</td>
    <td>${ipTime(row.quote_time)}${row.quote_price!=null?`<small>${money(row.quote_price)}</small>`:''}</td>
    <td>${esc(timing)}</td><td class="ip-reason">${esc(details)}<small>${esc(checks.join(' · '))}</small></td></tr>`;
}
document.addEventListener('toggle',e=>{if(e.target.id==='ip-entry-log'&&e.target.open)ipLoadLog();},true);
setInterval(ipLoadLog,5000);
setInterval(ipLoad,2500);
