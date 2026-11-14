'use strict';

function intradayRunTime(report){
  for(const value of [report.generated_at,report.created_at]){
    if(typeof value!=='string')continue;
    const time=Date.parse(value);if(Number.isFinite(time))return time;
  }
  return null;
}
function intradaySortReports(reports){
  return reports.filter(Boolean).sort((a,b)=>{
    const left=intradayRunTime(a)??-Infinity,right=intradayRunTime(b)??-Infinity;
    return left===right?0:left>right?-1:1;
  });
}
function intradayRunWhen(report){
  const time=intradayRunTime(report);
  return time===null?'Run time unavailable':new Date(time).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false})+' IST';
}

const intradayScenario={price:1000, movement:1, capital:10000, success:true, symbol:'', direction:'long'};
let intradayBacktest=null, intradaySmallTargetBacktest=null, intradaySmallShortBacktest=null, intradayRelianceLong=null, intradayRelianceShort=null, intradayShortBacktest=null, intradayPullbackBacktest=null, intradayRangeBacktest=null, intradayIndicatorBacktest=null, intradayTwoMinuteBacktest=null, intradayBacktestLoading=false, intradayBacktestError='';
let intradayEmaSarReports=[];
function intradayReports(){return intradaySortReports([intradayBacktest,intradayShortBacktest,intradaySmallTargetBacktest,intradaySmallShortBacktest,intradayRelianceLong,intradayRelianceShort,intradayPullbackBacktest,intradayRangeBacktest,intradayIndicatorBacktest,intradayTwoMinuteBacktest,...intradayEmaSarReports,...(typeof intradayCustomReports==='function'?intradayCustomReports():[])]);}

async function intradayLoadBacktest(){
  intradayBacktestLoading=true;intradayBacktestError='';
  try{
    const load=id=>api('intraday/backtests/'+id);
    const legacy=['hdfcbank-target','hdfcbank-short-target','hdfcbank-target02','hdfcbank-short-target02','reliance-target02','reliance-short-target02','hdfcbank-short-pullback','hdfcbank-short-range','hdfcbank-rsi-ma-sar','hdfcbank-rsi-ema-sar-vwap-2m'];
    const results=await Promise.allSettled([...legacy.map(load),load('ema-sar-rsi-variants').then(({ids})=>Promise.allSettled(ids.map(load)))]);
    const variants=results.pop();
    [intradayBacktest,intradayShortBacktest,intradaySmallTargetBacktest,intradaySmallShortBacktest,intradayRelianceLong,intradayRelianceShort,intradayPullbackBacktest,intradayRangeBacktest,intradayIndicatorBacktest,intradayTwoMinuteBacktest]=results.map(r=>r.status==='fulfilled'?r.value:null);
    intradayEmaSarReports=(variants.value??[]).filter(r=>r.status==='fulfilled').map(r=>r.value);
    intradayBacktestError=[...results,...(variants.value??[variants])].filter(r=>r.status==='rejected').map(r=>r.reason.message).join('; ');
  }
  catch(error){intradayBacktestError=error.message;}
  finally{intradayBacktestLoading=false;if(currentView==='intraday'){if(state)render();else intradayPrime();}}
}

function intradayBacktestView(){
  const r=intradayReports()[0];
  const emaVwapLink=typeof location!=='undefined'&&['127.0.0.1','localhost'].includes(location.hostname)
    ? '<a class="button" href="/ema-vwap">EMA / VWAP Lab</a>' : '';
  const rows=intradayReports().map(r=>`<tr class="intraday-backtest-row" data-intraday-report="${esc(r.id)}" data-run-time="${intradayRunTime(r)??''}" tabindex="0" aria-label="View ${esc(r.stock_name)} ${esc(r.strategy)} details"><td><button class="text-button" data-intraday-report="${esc(r.id)}">${esc(r.strategy)}</button><small class="intraday-run-time">Run · ${esc(intradayRunWhen(r))}</small>${r.exploratory?'<br><small>Exploratory · risk-sized · execution allowance included</small>':''}</td><td>${esc(r.stock_name)}<br><small>${esc(r.stock)} · ${r.direction==='both'?'Long / Short':r.direction==='short'?'Short':'Long'}</small></td><td>${r.success_days} / ${r.failure_days}${r.outcome_basis==='net_day_pnl'?'<br><small>Net day P&L</small>':''}<br><small>${(r.trade_count??r.days.length)} trades · ${(r.skipped_count??r.skipped.length)} skipped</small></td><td>${money(r.total_gross_pnl)}</td><td>${money(r.total_charges)}</td><td class="${r.final_pnl>=0?'positive':'negative'}">${money(r.final_pnl)}</td><td>${money(r.final_capital)}</td></tr>`).join('');
  return `<section class="panel intraday-backtests"><div class="panel-body"><div class="intraday-history-heading"><h2>Historical backtests</h2><div>${emaVwapLink} <button type="button" class="button primary" id="intraday-new-backtest">Backtest</button></div></div>${typeof intradayBacktestStatus==='function'?intradayBacktestStatus():''}<p class="settings-context">Capital, buying power and position sizing are specified in each report · Zerodha charges. Baselines use full 5× exposure; new short setups risk 0.25% per trade, capped at 5×, with 2 bps execution allowance per side.</p>${intradayBacktestError?`<p role="status">Some reports unavailable: ${esc(intradayBacktestError)}</p><button class="button" id="intraday-backtest-retry">Retry backtests</button>`:''}${r?`
    <p>${esc(r.start)} → ${esc(r.end)} · Newest runs first · Trading-day counts are shown per strategy.</p>
    <div class="table-wrap"><table><thead><tr><th>Strategy description</th><th>Stock name</th><th>Success / failure days</th><th>Total profit / loss<br><small>Before charges</small></th><th>Total charges in trade</th><th>Final profit / loss<br><small>After charges</small></th><th>Final capital</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="settings-context">Select an entry for its rules, graph and trade ledger. For standard runs, success means target reached; reversal runs classify days by combined net P&L after both trades. New short setups use stops and a 30-minute limit. Different sizing and execution assumptions mean returns are not a controlled signal-only comparison. Exploratory results have no untouched validation period.</p>`:
    `<p role="status">${intradayBacktestLoading?'Loading backtest…':esc(intradayBacktestError||'Backtest unavailable.')}</p>${intradayBacktestError?'<button class="button" id="intraday-backtest-retry">Retry backtest</button>':''}`}</div></section>`;
}

function intradayBacktestDetails(id){
  const r=intradayReports().find(r=>!id||r.id===id);if(!r)return;
  if(r.strategy_type==='ema_sar_rsi'){intradayEmaSarDetails(r);return;}
  if(['rsi_ma_sar','rsi_ema_sar_vwap_2m'].includes(r.strategy_type)){intradayIndicatorDetails(r);return;}
  if(r.custom&&!r.days){void intradayOpenCustomReport(r.id);return;}
  const short=r.direction==='short';
  const ledger=r.reverse_once_on_stop&&r.trades?r.trades:r.days;
  const labels=[r.reverse_once_on_stop?'Date / trade':'Date','Target result','Opening capital',r.reverse_once_on_stop?'Entry / side':r.exploratory?'Sell / entry minute':short?'Sell · '+(r.entry_time||'09:30'):'Buy · '+(r.entry_time||'09:30'),'Target / stop',r.reverse_once_on_stop?'Exit / minute':short?'Buy back / minute':'Sell / minute','Shares','Gross P&L','Charges','Net P&L','Closing capital'];
  const cells=ledger.map(d=>{const values=[`${esc(d.date)}${r.reverse_once_on_stop?`<br><small>Trade ${d.leg_number} · ${d.direction==='short'?'Sell':'Buy'}</small>`:''}`,d.outcome==='success'?'Success':'Failure',money(d.opening_capital),`${money(d.entry_price)}${r.reverse_once_on_stop?`<br><small>${esc(d.entry_time)} IST · ${d.direction==='short'?'Sell':'Buy'}</small>`:''}${r.exploratory?`<br><small>${esc(d.entry_time)} IST · signal ${esc(d.signal_time)}<br>${esc(d.entry_reason)}</small>`:''}`,`${money(d.target_price)}${d.stop_price?`<br><small>Stop ${money(d.stop_price)}${d.stop_active_from?`<br>from ${esc(d.stop_active_from)}`:''}</small>`:''}`,`${money(d.exit_price)}<br><small>${esc(d.exit_time)} IST${d.exit_reason?'<br>'+esc(d.exit_reason)+(d.ambiguous_exit?' *':''):''}</small>`,number(d.quantity,0),money(d.gross_pnl),`<details><summary>${money(d.charges)}</summary>${Object.entries(d.fees).filter(([,v])=>v).map(([k,v])=>`<div>${esc(k.toUpperCase())}: ${money(v)}</div>`).join('')}</details>`,money(d.net_pnl),money(d.closing_capital)];return `<tr>${values.map((value,i)=>`<td data-label="${esc(labels[i])}"${i===9?` class="${d.net_pnl>=0?'positive':'negative'}"`:''}>${value}</td>`).join('')}</tr>`;}).join('');
  modal(`${r.stock_name} · ${short?'Short':'Long'} · ${r.exploratory?'Signal entry':(r.entry_time||'09:30')+' target'} backtest`,`<p>${esc(r.strategy)}</p><p>${esc(r.start)} → ${esc(r.end)} · ${r.outcome_basis==='net_day_pnl'?`${r.success_days} profitable / ${r.failure_days} non-profitable days`:`${r.success_days} target successes / ${r.failure_days} failures`} · ${r.net_profitable_days} net profitable days${r.reverse_once_on_stop?` · ${r.reversal_count} reversals`:''}${r.stop_loss_enabled?` · ${r.stop_loss_exits??r.stop_loss_days} stop-loss exits`:''} · ${(r.skipped_count??r.skipped.length)} skipped sessions</p>
    ${r.exploratory?`<p>Exploratory: this period was already inspected. Fixed rules; no out-of-sample validation. Session-close maximum drawdown: ${pct(r.max_drawdown_pct)} · Profit factor: ${r.profit_factor===null?'N/A':number(r.profit_factor,2)} · Net expectancy / trade: ${money(r.expectancy_rupees)}</p>`:''}
    <div class="intraday-summary"><div>Starting capital<br><b>${money(r.starting_capital)}</b></div><div>Gross P&L<br><b>${money(r.total_gross_pnl)}</b></div><div>Total charges<br><b>${money(r.total_charges)}</b></div><div>Net P&L<br><b>${money(r.final_pnl)}</b></div><div>Final capital<br><b>${money(r.final_capital)}</b></div><div>Net return<br><b>${pct(r.return_pct)}</b></div></div>
    <h3>Capital after each trading day</h3>${equitySvg(r.curve)}
    <details class="intraday-fees"><summary>Execution assumptions & data coverage</summary><ul>${r.assumptions.map(a=>`<li>${esc(a)}</li>`).join('')}</ul><p>${esc(r.data_source)} · ${r.expected_sessions} verified sessions. Generated ${esc(r.generated_at)}.</p><p>${r.fee_sources.map((url,i)=>`<a href="${esc(url)}" target="_blank" rel="noopener">Fee source ${i+1}</a>`).join(' · ')}</p><p>Input SHA-256: <code style="overflow-wrap:anywhere">${esc(r.input_sha256)}</code></p>${(r.skipped_count??r.skipped.length)?`<p>Skipped: ${r.skipped.map(d=>`${esc(d.date)} — ${esc(d.reason)}`).join('; ')}</p>`:''}</details>
    <h3>Daily trades</h3><div class="table-wrap intraday-daily-ledger"><table><thead><tr>${labels.map(label=>`<th scope="col">${esc(label)}</th>`).join('')}</tr></thead><tbody>${cells}</tbody></table></div>`);
}

function intradayIndicatorDetails(r){
  const twoMinute=r.interval_minutes===2;
  const columns=[['date','Date'],['direction','Direction'],['signal_time','Signal candle'],['entry_time','Entry at close'],
    ['signal_open','Signal open'],['signal_high','Signal high'],['signal_low','Signal low'],['signal_close','Signal close'],
    ['rsi','RSI 14'],['ma','SMA 20'],['sar','SAR'],['quantity','Shares'],['entry_price','Entry'],
    ['target_price','Target'],['stop_price','Stop'],['skipped_candle_time','Ignored candle'],['monitoring_from','Monitor from'],
    ['exit_time','Exit minute'],['exit_side','Exit order'],['exit_price','Exit'],['exit_reason','Exit reason'],
    ['ambiguous_exit','Both touched'],['gross_pnl','Gross P&L'],['brokerage','Brokerage'],['other_charges','Other charges'],
    ['net_pnl','Net P&L'],['closing_capital','Capital']];
  if(twoMinute){
    columns[3]=['entry_time','Entry fill candle'];
    columns.splice(columns.findIndex(([k])=>k==='ma'),1,['ema','EMA 20'],['vwap','VWAP'],['wick_ratio','Wicks / range']);
    columns.splice(3,0,['signal_close_time','Signal completed'],['entry_trigger','Entry trigger'],['entry_gap','Entry gap']);
    if(r.stop_active_from)columns.push(['stop_active_from','Stop enabled at'],['stop_monitoring_from','Stop monitoring from']);
  }
  const rows=r.days.map(d=>`<tr>${columns.map(([key,label])=>`<td data-label="${esc(label)}"${key==='net_pnl'?` class="${d[key]>=0?'positive':'negative'}"`:''}>${d[key]==null?'—':typeof d[key]==='number'?number(d[key],key==='quantity'?0:key==='wick_ratio'?4:2):esc(d[key])}</td>`).join('')}</tr>`).join('');
  const entryNote=twoMinute?'Two-minute candles start at 09:15. Entries require a subsequent breakout after signal completion; fill times label the two-minute candle, not an exact tick. Entry-candle exits are not assessed, and the next candle is ignored; the 15:15 exit overrides this skip.':'Candle labels identify minute starts. Entry uses the completed signal candle close one minute later. The following candle is ignored for exits.';
  modal(`${r.stock} · ${twoMinute?'2m RSI / EMA / SAR / VWAP':'RSI / SMA / SAR'} backtest`,`<p>${esc(r.strategy)}</p>
    <p>Requested ${esc(r.requested_start)} → ${esc(r.requested_end)} · Data ${esc(r.start)} → ${esc(r.end)} · Warmup ${esc(r.warmup_day)} · All times IST.</p>
    ${(r.warnings||[]).map(w=>`<p role="status">${esc(w)}</p>`).join('')}
    ${twoMinute?`<p>Starting equity ${money(r.starting_capital)} · initial buying power ${money(r.starting_buying_power)} at ${r.leverage}× leverage. ${r.config.wick_filter_enabled===false?'Wick filter disabled':`Combined wicks ≤${r.config.max_wick_ratio*100}% of range`}; long RSI &gt;${r.config.long_rsi_above}, short RSI &lt;${r.config.short_rsi_below}. Indicators run before ${esc(r.entry_after)}; VWAP resets each session.${r.stop_active_from?` Stop loss is disabled before ${esc(r.stop_active_from)} IST; targets remain active after the candle skip.`:''}</p>`:''}
    <p>${r.trade_count} trades · ${r.success_days} target exits · ${r.stop_loss_exits} stop exits · ${r.net_profitable_days} net profitable days · ${r.skipped.length} no-trade sessions.</p>
    <div class="intraday-summary"><div>Starting capital<br><b>${money(r.starting_capital)}</b></div><div>Gross P&L<br><b>${money(r.total_gross_pnl)}</b></div><div>Total charges<br><b>${money(r.total_charges)}</b></div><div>Net P&L<br><b>${money(r.final_pnl)}</b></div><div>Final capital<br><b>${money(r.final_capital)}</b></div><div>Net return<br><b>${pct(r.return_pct)}</b></div></div>
    <p>Daily maximum drawdown ${pct(r.max_drawdown_pct)} · Profit factor ${r.profit_factor===null?'N/A':number(r.profit_factor,2)} · Net expectancy ${money(r.expectancy_rupees)} per trade.</p>
    ${equitySvg(r.curve)}<details><summary>Rules, execution and coverage</summary><ul>${r.assumptions.map(a=>`<li>${esc(a)}</li>`).join('')}</ul><p>${esc(r.data_source)} · ${r.expected_sessions} verified sessions plus warmup. Generated ${esc(r.generated_at)}.</p><p>${r.fee_sources.map((url,i)=>`<a href="${esc(url)}" target="_blank" rel="noopener">Fee source ${i+1}</a>`).join(' · ')}</p><p>Input SHA-256: <code style="overflow-wrap:anywhere">${esc(r.input_sha256)}</code></p></details>
    <h3>Daily trades</h3><p>${entryNote} Short exits BUY to cover; ambiguous candles use stop first.</p>
    <div class="table-wrap intraday-daily-ledger"><table><thead><tr>${columns.map(([,label])=>`<th scope="col">${esc(label)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
    ${r.skipped.length?`<details><summary>No-trade sessions</summary><ul>${r.skipped.map(d=>`<li>${esc(d.date)} — ${esc(d.reason)}</li>`).join('')}</ul></details>`:''}`);
}

function intradayEmaSarLedger(r,page=0){
  const size=100, first=page*size, end=Math.min(first+size,r.days.length);
  if(!r.days.length)return '<p>No trades qualified.</p>';
  const columns=[['date','Date'],['direction','Side'],['entry_time','Entry time'],['entry_price','Entry'],
    ['exit_time','Exit time'],['exit_price','Exit'],['exit_reason','Exit reason'],['quantity','Shares'],
    ['rsi',`RSI ${r.config.rsi_period}${r.config.rsi_filter===false?' (reference)':''}`],['ema',`EMA ${r.config.ema_period}`],['sar','SAR'],['gap_pct','Gap %'],
    ['gross_pnl','Gross P&L'],['charges','Charges'],['net_pnl','Net P&L'],['closing_capital','Equity']];
  if(r.config.stop_loss_pct!=null)columns.splice(4,0,['stop_price','Stop price']);
  if(r.stock_results){columns.splice(1,0,['stock','Stock']);columns[columns.length-1][1]=r.capital_slots?'Portfolio equity':'Stock equity';}
  const rows=r.days.slice(first,end).map(trade=>`<tr>${columns.map(([key,label])=>{
    const value=trade[key];
    return `<td data-label="${esc(label)}">${typeof value==='number'?number(value,key==='quantity'?0:2):esc(value??'—')}</td>`;
  }).join('')}</tr>`).join('');
  return `<p>Trades ${number(first+1,0)}–${number(end,0)} of ${number(r.days.length,0)}</p>
    <div class="table-wrap intraday-daily-ledger"><table><thead><tr>${columns.map(([,label])=>`<th scope="col">${esc(label)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
    <p><button type="button" class="button" data-ema-sar-page="${page-1}" ${page===0?'disabled':''}>Previous trades</button>
    <button type="button" class="button" data-ema-sar-page="${page+1}" ${end===r.days.length?'disabled':''}>Next trades</button></p>`;
}

function intradayEmaSarStocks(stocks, shared, standalone=false){
  const labels=['Stock','Trades','Gross P&L','Charges','Net P&L'];
  if(!shared)labels.push('Return','Ending equity');
  if(standalone)labels.push('XIRR');
  const rows=stocks.map(s=>{
    const values=[esc(s.stock),number(s.trade_count,0),money(s.total_gross_pnl),money(s.total_charges),
      money(s.final_pnl)];
    if(!shared)values.push(pct(s.return_pct),money(s.final_capital));
    if(standalone)values.push(Number.isFinite(s.xirr_pct)?pct(s.xirr_pct):'—');
    return `<tr>${values.map((value,i)=>`<td data-label="${labels[i]}">${value}</td>`).join('')}</tr>`;
  }).join('');
  const heading=standalone?'Standalone backtests by stock':'Results by stock';
  const note=standalone?`<p>Each stock was replayed independently with ${money(stocks[0].starting_capital)} and one position slot.</p>`:'';
  return `<h3>${heading}</h3>${note}<div class="table-wrap intraday-daily-ledger"><table><thead><tr>${labels.map(label=>`<th scope="col">${label}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>`;
}

function intradayEmaSarDetails(r){
  const metrics=[['Starting equity',money(r.starting_capital)],['Gross P&L',money(r.total_gross_pnl)],
    ['Charges',money(r.total_charges)],['Net P&L',money(r.final_pnl)],['Ending equity',money(r.final_capital)],
    ['Net return',pct(r.return_pct)]];
  if(Number.isFinite(r.xirr_pct))metrics.push(['XIRR',pct(r.xirr_pct)]);
  const allocation=r.capital_slots?`${r.capital_slots} shared slots · ${money(r.capital_per_slot)} initial equity per slot · ${r.stock_results.length} stocks`
    :r.stock_results?`${r.stock_results.length} independent accounts · ${money(r.capital_per_stock)} starting equity per stock`:'';
  modal(`${r.stock} · EMA / SAR${r.config.rsi_filter===false?' · RSI filter off':' / RSI'} backtest`,`<p>${esc(r.strategy)}</p>
    <p>${esc(r.start)} → ${esc(r.end)} · ${r.expected_sessions} verified sessions · All times IST.</p>
    ${r.stock_results?`<p>${allocation} · ${r.stock_results.filter(s=>s.final_pnl>0).length} net profitable stocks</p>`:''}
    ${r.warnings.map(w=>`<p role="status">${esc(w)}</p>`).join('')}
    <div class="intraday-summary">${metrics.map(([label,value])=>`<div>${label}<br><b>${value}</b></div>`).join('')}</div>
    <p>${number(r.trade_count,0)} trades · ${number(r.winning_trades,0)} net winners · Max realized drawdown ${number(r.max_drawdown_pct,2)}% · Profit factor ${r.profit_factor===null?'—':number(r.profit_factor,2)}</p>
    <p>Long ${number(r.sides.long.trades,0)} trades, ${money(r.sides.long.net_pnl)} net · Short ${number(r.sides.short.trades,0)} trades, ${money(r.sides.short.net_pnl)} net</p>
    <h3>End-of-session equity</h3>${equitySvg(r.curve)}
    <details><summary>Rules, fills and coverage</summary><ul>${r.assumptions.map(a=>`<li>${esc(a)}</li>`).join('')}</ul>
    <p>${esc(r.data_source)} · Requested ${esc(r.requested_start)} → ${esc(r.requested_end)} · ${r.warmup_sessions} warmup sessions from ${esc(r.warmup_day)}.</p>
    <p>${[...r.fee_sources.map((url,i)=>[url,`Fee source ${i+1}`]),...(r.corporate_action_source?[[r.corporate_action_source,'NSE corporate actions']]:[]),...(r.membership_source?[[r.membership_source,'Nifty 50 constituents']]:[])].map(([url,label])=>`<a href="${esc(url)}" target="_blank" rel="noopener">${esc(label)}</a>`).join(' · ')}</p></details>
    ${r.stock_results?intradayEmaSarStocks(r.stock_results,r.capital_slots):''}
    ${r.standalone_stock_results?.length?intradayEmaSarStocks(r.standalone_stock_results,false,true):''}
    <h3>Trade ledger</h3><div id="ema-sar-ledger" data-ema-sar-report="${esc(r.id)}">${intradayEmaSarLedger(r)}</div>`);
}

document.addEventListener('click',event=>{
  const report=event.target.closest('[data-intraday-report]');if(report)intradayBacktestDetails(report.dataset.intradayReport);
  const page=event.target.closest('[data-ema-sar-page]');
  if(page&&!page.disabled){
    const ledger=page.closest('#ema-sar-ledger');
    const result=intradayReports().find(r=>r.id===ledger?.dataset.emaSarReport);
    if(!result)return;
    const buttonPosition=page.matches(':last-of-type')?'last':'first';
    ledger.innerHTML=intradayEmaSarLedger(result,Number(page.dataset.emaSarPage));
    (ledger.querySelector(`[data-ema-sar-page]:${buttonPosition}-of-type:not(:disabled)`)||
      ledger.querySelector('[data-ema-sar-page]:not(:disabled)'))?.focus();
  }
  if(event.target.id==='intraday-backtest-retry')void intradayLoadBacktest();
});
document.addEventListener('keydown',event=>{
  if(event.target.matches('tr[data-intraday-report]')&&['Enter',' '].includes(event.key)){event.preventDefault();intradayBacktestDetails(event.target.dataset.intradayReport);}
});
let intradayStocks=null, intradayStockError='', intradayStockLoading=false, intradayQuoteVersion=0, intradayPriceNote='Manual entry price', intradayQuoteLoading=false;
try{
  const cached=JSON.parse(sessionStorage.getItem('trader-intraday-members')||'null');
  if(cached&&Date.now()-cached.saved_at<3600000&&Array.isArray(cached.data?.stocks)&&cached.data.stocks.length>=45)intradayStocks=cached.data;
}catch{/* A blocked browser cache does not prevent manual calculations. */}

function intradayPrime(){
  if(location.hash!=='#intraday')return;
  currentView='intraday';$('#view').innerHTML=intradayCalculatorView();
}

function intradayCalculate({price,movement,capital,success,direction='long'}){
  if(![price,movement,capital].every(Number.isFinite)||price<=0||capital<0||movement<0||movement>=100) return null;
  const quantity=Math.floor(capital*5/price), sign=success?1:-1;
  const exit=price*(1+(direction==='short'?-1:1)*sign*movement/100);
  const entryValue=quantity*price, exitValue=quantity*exit;
  const buy=direction==='short'?exitValue:entryValue, sell=direction==='short'?entryValue:exitValue;
  const turnover=buy+sell;
  const fees={brokerage:Math.min(20,buy*.0003)+Math.min(20,sell*.0003), stt:sell*.00025,
    exchange:turnover*.000030699, ipft:turnover*.000000001, sebi:turnover*.000001, stamp:buy*.00003};
  fees.gst=.18*(fees.brokerage+fees.exchange+fees.ipft+fees.sebi);
  const charges=Object.values(fees).reduce((a,b)=>a+b,0), gross=sell-buy, net=gross-charges;
  return {quantity,exit,entryValue,margin:entryValue/5,gross,fees,charges,net,balance:capital+net,returnPct:capital?net/capital*100:0};
}

function intradayResults(){
  const r=intradayCalculate(intradayScenario);
  if(!r)return '<div class="notice warn" role="alert">Enter a price above zero, capital of zero or more, and movement below 100%.</div>';
  const labels={brokerage:'Brokerage · 0.03% per order, capped at ₹20',stt:'STT · 0.025% of sell value',exchange:'NSE transaction charge · 0.0030699%',ipft:'NSE IPFT · ₹0.01 / crore',sebi:'SEBI · ₹10 / crore',stamp:'Stamp duty · 0.003% of buy value',gst:'GST · 18% on brokerage, exchange, IPFT & SEBI'};
  return `<div class="intraday-net ${r.net>=0?'positive':'negative'}"><span>Final ${r.net>=0?'profit':'loss'} after charges</span><strong>${money(r.net)}</strong><small>${pct(r.returnPct)} on your capital</small></div>
    ${!r.quantity?'<div class="notice warn">Capital × 5 is below one share. No trade; no charges.</div>':''}
    <dl class="intraday-summary"><div><dt>Entry price</dt><dd>${money(intradayScenario.price)}</dd></div><div><dt>Exit price</dt><dd>${money(r.exit)}</dd></div><div><dt>Gross ${r.gross>=0?'profit':'loss'}</dt><dd>${money(r.gross)}</dd></div><div><dt>Charges</dt><dd>${money(r.charges)}</dd></div></dl>
    <details class="intraday-fees"><summary>${number(r.quantity,0)} shares ${intradayScenario.direction==='short'?'sold':'purchased'} · Details & charges</summary>
    <p class="intraday-equation">${number(r.quantity,0)} shares × ${money(intradayScenario.price)} × ${intradayScenario.success?'+':'−'}${number(intradayScenario.movement)}% − ${money(r.charges)} = <b>${money(r.net)}</b></p>
    <dl class="intraday-totals"><div><dt>Final capital</dt><dd>${money(r.balance)}</dd></div><div><dt>Position value</dt><dd>${money(r.entryValue)}</dd></div><div><dt>Margin used / unused</dt><dd>${money(r.margin)} / ${money(intradayScenario.capital-r.margin)}</dd></div>${Object.entries(labels).map(([key,label])=>`<div><dt>${label}</dt><dd>${money(r.fees[key])}</dd></div>`).join('')}</dl>
    <p class="settings-context">Shares = floor(capital × 5 ÷ entry price). Success means a move in your trade’s favour; a small gross profit can become a net loss after charges. Assumes one entry and one manual exit, with 5× leverage and whole shares. Keep cash for fees. Leverage and contract-note rounding can vary. Excludes slippage, dealer/auto-square-off fees, AMC and income tax. <a href="https://zerodha.com/charges/" target="_blank" rel="noopener">Zerodha rates</a> · checked 4 Nov 2026.</p>
    ${intradayStocks?`<p class="settings-context">${intradayStocks.cached?'Saved':'Official'} Nifty 50 membership · ${esc(intradayStocks.as_of||'date unavailable')}</p>`:''}</details>`;
}

function intradayLever(key,label,min,max,step,prefix=''){
  const value=intradayScenario[key];
  const rangeMax=Math.max(key==='movement'?5:key==='capital'?100000:max,value);
  return `<div class="intraday-lever"><div class="intraday-lever-row"><label for="intraday-${key}">${label}</label><div class="intraday-number"><span>${prefix}</span><input id="intraday-${key}" data-intraday="${key}" type="number" min="${min}" step="${step}" value="${value}"></div></div><input aria-label="${label} slider" data-intraday="${key}" type="range" min="${min}" max="${rangeMax}" step="${step}" value="${value}"></div>`;
}

function intradayCalculatorView(){
  if(typeof intradayEnsureCustom==='function')intradayEnsureCustom();
  if(!intradayStocks&&!intradayStockLoading&&!intradayStockError)void intradayLoadStocks();
  if(!intradayBacktest&&!intradayBacktestLoading&&!intradayBacktestError)void intradayLoadBacktest();
  return `<div class="intraday-page"><div class="intraday-heading"><h1>Intraday equation</h1><span class="badge" title="Zerodha NSE equity intraday">5× leverage</span></div>
    <section class="panel"><div class="panel-body intraday-stock"><label class="field"><span>Nifty 50 stock</span><select id="intraday-stock"><option value="">Manual price</option>${(intradayStocks?.stocks||[]).map(s=>`<option value="${esc(s.symbol)}" ${s.symbol===intradayScenario.symbol?'selected':''}>${esc(s.symbol)} · ${esc(s.name)}</option>`).join('')}</select></label><button class="button" id="intraday-reset-price" aria-label="Reset to stock price" ${!intradayScenario.symbol||intradayQuoteLoading?'disabled':''}>Reset price</button><p id="intraday-price-note" role="status">${esc(intradayQuoteLoading?'Loading stock price…':intradayPriceNote)}</p>${intradayStockLoading||intradayStockError?`<p class="intraday-membership" role="status">${intradayStockLoading?'Loading Nifty 50 stocks…':esc(intradayStockError)+' <button class="text-button" id="intraday-retry">Retry</button>'}</p>`:''}</div></section>
    <div class="intraday-grid"><section class="panel"><div class="panel-body">
    ${intradayLever('price','Stock price',.01,10000,.01,'₹')}${intradayLever('movement','Movement (%)',0,99.99,.01)}${intradayLever('capital','Capital',0,1000000,1,'₹')}
    <div class="intraday-trade-options"><fieldset class="intraday-outcome"><legend class="intraday-sr-only">Trade outcome</legend><label><input type="radio" name="intraday-outcome" value="success" ${intradayScenario.success?'checked':''}> Success</label><label><input type="radio" name="intraday-outcome" value="failure" ${!intradayScenario.success?'checked':''}> Failure</label></fieldset>
    <select id="intraday-direction" aria-label="Trade direction"><option value="long" ${intradayScenario.direction==='long'?'selected':''}>Long</option><option value="short" ${intradayScenario.direction==='short'?'selected':''}>Short</option></select></div></div></section>
    <section class="panel"><div id="intraday-result" class="panel-body" aria-live="polite">${intradayResults()}</div></section></div>${intradayBacktestView()}</div>`;
}

async function intradayLoadStocks(){
  intradayStockLoading=true;intradayStockError='';
  try{
    intradayStocks=await api('intraday/stocks');
    try{sessionStorage.setItem('trader-intraday-members',JSON.stringify({saved_at:Date.now(),data:intradayStocks}));}catch{/* optional cache */}
  }catch(error){intradayStockError=error.message;}
  finally{intradayStockLoading=false;if(currentView==='intraday'){if(state)render();else intradayPrime();}}
}
async function intradayApplyPrice(){
  const symbol=intradayScenario.symbol, version=++intradayQuoteVersion;
  if(!symbol){intradayQuoteLoading=false;intradayPriceNote='Manual entry price';render();return;}
  intradayQuoteLoading=true;render();
  try{
    const member=intradayStocks?.stocks.find(s=>s.symbol===symbol);
    const saved=intradayStocks?.price_mode==='saved_close'?state?.instruments?.find(s=>s.isin===member?.isin):null;
    const quote=Number.isFinite(saved?.close)&&saved.close>0
      ?{price:saved.close,as_of:saved.last,source:'Saved daily close'}
      :await api('intraday/price/'+encodeURIComponent(symbol));
    if(version!==intradayQuoteVersion)return;
    intradayScenario.price=quote.price;
    const raw=String(quote.as_of||'');
    const stamp=/^\d{13}$/.test(raw)?new Date(Number(raw)):new Date(raw);
    const date=Number.isNaN(stamp.getTime())?'time unavailable':stamp.toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})+' IST';
    intradayPriceNote=`${symbol} · ${quote.source} · ${date}`;
  }catch(error){if(version===intradayQuoteVersion)intradayPriceNote=`${symbol}: ${error.message} Price unchanged.`;}
  finally{if(version===intradayQuoteVersion){intradayQuoteLoading=false;if(currentView==='intraday')render();}}
}
document.addEventListener('input',event=>{
  const key=event.target.dataset?.intraday;if(!key)return;
  intradayScenario[key]=event.target.value===''?NaN:Number(event.target.value);
  document.querySelectorAll(`[data-intraday="${key}"]`).forEach(input=>{if(input!==event.target){if(input.type==='range'&&intradayScenario[key]>Number(input.max))input.max=intradayScenario[key];input.value=event.target.value;}});
  if(key==='price'){++intradayQuoteVersion;intradayQuoteLoading=false;intradayPriceNote='Manual entry price'+(intradayScenario.symbol?' · '+intradayScenario.symbol:'');$('#intraday-price-note').textContent=intradayPriceNote;$('#intraday-reset-price').disabled=!intradayScenario.symbol;}
  $('#intraday-result').innerHTML=intradayResults();
});
document.addEventListener('change',event=>{
  if(event.target.id==='intraday-stock'){intradayScenario.symbol=event.target.value;void intradayApplyPrice();}
  if(event.target.name==='intraday-outcome'){intradayScenario.success=event.target.value==='success';$('#intraday-result').innerHTML=intradayResults();}
  if(event.target.id==='intraday-direction'){intradayScenario.direction=event.target.value;$('#intraday-result').innerHTML=intradayResults();}
});
document.addEventListener('click',event=>{
  if(event.target.id==='intraday-reset-price')void intradayApplyPrice();
  if(event.target.id==='intraday-retry'){void intradayLoadStocks();render();}
});
