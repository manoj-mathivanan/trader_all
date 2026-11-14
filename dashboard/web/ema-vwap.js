'use strict';

const element = id => document.getElementById(id);
const form = element('config-form');
const currency = new Intl.NumberFormat('en-IN', {style:'currency', currency:'INR'});
const count = new Intl.NumberFormat('en-IN');
const money = value => currency.format(value);
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
})[char]);
const signClass = value => value < 0 ? 'negative' : 'positive';
const base = '/api/ema-vwap';
const pageSize = 50;
const numeric = ['timeframe','emaPeriod','targetPct','minEmaVwapDiffPct','slSpreadDiff','bodyPct',
  'capital','leverage','riskPerTradePct','brokeragePct','brokerageCap'];
const settingsLabels = Object.fromEntries([...form.elements].filter(field => field.name)
  .map(field => [field.name, field.closest('label').firstChild.textContent.trim()]));

let options;
let selectedStocks = new Set();
let activeRun;
let submitting = false;
let result;
let displayedRun;
let resultRequest = 0;
let ledgerRequest = 0;
let pageOffset = 0;
let pageRows = [];
let sessionRequest = 0;
let sessionObserver;
let sessionChart;
let sessionOverlaysRegistered = false;

async function api(path, config) {
  const response = await fetch(base + path, config ? {
    method:'POST', headers:{'Content-Type':'application/json','X-Trader-Request':'local-ui'},
    body:JSON.stringify(config)
  } : undefined);
  const data = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? data.detail.map(issue => {
      const field = settingsLabels[issue.loc.at(-1)];
      return field ? `${field}: ${issue.msg}` : issue.msg;
    }).join(' ') : data.detail;
    throw new Error(detail || `Request failed (${response.status}).`);
  }
  return data;
}

function updateControls() {
  const risk = form.elements.sizingMode.value === 'risk_managed';
  form.elements.riskPerTradePct.disabled = !risk;
  element('risk-context').hidden = !risk;
  const capital = Number(form.elements.capital.value);
  const leverage = Number(form.elements.leverage.value);
  element('capital-context').textContent = capital && leverage ?
    `${money(capital * leverage)} buying power per stock. ${money(capital * selectedStocks.size)} combined base capital for ${selectedStocks.size} selected.` : '';
  element('selection-count').textContent = `${selectedStocks.size} selected`;
  element('run-button').disabled = !options || !selectedStocks.size || !!activeRun || submitting;
}

function drawStocks() {
  const search = element('stock-search').value.trim().toUpperCase();
  const matches = options.stocks.filter(stock => stock.symbol.includes(search));
  element('stock-list').innerHTML = matches.map(({symbol}) => `<label><input type="checkbox" value="${escapeHtml(symbol)}" ${selectedStocks.has(symbol) ? 'checked' : ''}>${escapeHtml(symbol)}</label>`).join('') || '<p class="hint">No matching stocks.</p>';
  updateControls();
}

function applySettings(config) {
  for (const [name, value] of Object.entries(config)) {
    if (name !== 'stocks' && form.elements.namedItem(name)) form.elements[name].value = value;
  }
  const available = new Set(options.stocks.map(stock => stock.symbol));
  selectedStocks = new Set(config.stocks.filter(symbol => available.has(symbol)));
  element('stock-search').value = '';
  drawStocks();
}

function readSettings() {
  const values = Object.fromEntries(new FormData(form));
  for (const field of numeric) values[field] = Number(form.elements[field].value);
  values.stocks = options.stocks.map(stock => stock.symbol).filter(symbol => selectedStocks.has(symbol));
  return values;
}

function showProgress(job) {
  element('job-status').hidden = false;
  element('job-message').textContent = job.message;
  element('job-count').textContent = `${job.completed} / ${job.total} stocks`;
  element('job-progress').max = job.total;
  element('job-progress').value = job.completed;
}

async function refreshRuns() {
  const {runs} = await api('/runs');
  const completed = runs.filter(run => run.status === 'complete');
  element('saved-runs').innerHTML = '<option value="">Choose a previous run</option>' + completed.map(run => {
    const config = run.config;
    const time = new Date(run.createdAt).toLocaleString('en-IN', {timeZone:'Asia/Kolkata'});
    const universe = config.stocks.length === 1 ? config.stocks[0] : `${config.stocks.length} stocks`;
    return `<option value="${escapeHtml(run.id)}">${escapeHtml(`${time} IST · ${universe} · ${config.timeframe}m · ${money(run.summary.net)}`)}</option>`;
  }).join('');
  if (displayedRun) element('saved-runs').value = displayedRun;
  return completed;
}

async function pollRun() {
  if (!activeRun) return;
  const id = activeRun;
  element('retry-status').hidden = true;
  try {
    const job = await api(`/runs/${id}`);
    showProgress(job);
    if (job.status === 'queued' || job.status === 'running') {
      setTimeout(pollRun, 750);
      return;
    }
    activeRun = undefined;
    updateControls();
    if (job.status === 'failed') {
      element('result-error').textContent = job.message;
      return;
    }
    await openResult(id);
    element('result-title').scrollIntoView({block:'start'});
    await refreshRuns();
  } catch (error) {
    element('result-error').textContent = error.message;
    element('retry-status').hidden = !activeRun;
  }
}

function table(headers, rows) {
  return `<table><thead><tr>${headers.map(header => `<th scope="col">${header}</th>`).join('')}</tr></thead><tbody>${rows.map(row => `<tr>${row.map(value => `<td>${value}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function exitReasonLabel(reason) {
  if (reason === 'TARGET HIT') return 'Profit target hit';
  if (reason === 'SPREAD SL HIT') return 'EMA–VWAP spread stop';
  const cutoff = /^(\d{2}:\d{2}) INTRADAY CLOSE$/.exec(reason);
  return cutoff ? `Scheduled exit (${cutoff[1]} IST)` : reason;
}

function drawBreakdown() {
  const rows = result[element('breakdown-mode').value];
  const historicalSlippage = result.config.slippageBps > 0;
  element('breakdown').innerHTML = rows.length ? table(['Period / Stock','Trades','Gross','Fees',...(historicalSlippage?['Slippage']:[]),'Net','Win rate'], rows.map(row => [
    escapeHtml(row.key), count.format(row.trades), money(row.gross), money(row.fees), ...(historicalSlippage?[money(row.slippage)]:[]),
    `<strong class="${signClass(row.net)}">${money(row.net)}</strong>`, `${row.winRate.toFixed(2)}%`
  ])) : '<p>No trades in this run.</p>';
}

function drawCurve(days) {
  if (!days.length) {
    element('curve').innerHTML = '<p>No trades in this run.</p>';
    return;
  }
  const values = [0, ...days.map(day => day.cumulativeNet)];
  const low = Math.min(...values), high = Math.max(...values);
  const left = 110, right = 740, top = 23, bottom = 188;
  const y = value => bottom - (value - low) / (high - low || 1) * (bottom - top);
  const points = values.map((value, index) => `${left+(right-left)*index/(values.length-1)},${y(value)}`).join(' ');
  const zero = y(0);
  element('curve').innerHTML = `<svg viewBox="0 0 755 222" role="img" aria-label="Cumulative net profit and loss over trading dates"><line x1="${left}" y1="${zero}" x2="${right}" y2="${zero}" stroke="#bba99c" stroke-dasharray="4 4"/><polyline points="${points}" fill="none" stroke="${values.at(-1)<0?'#ae3342':'#26725a'}" stroke-width="2.5" vector-effect="non-scaling-stroke"/>${[...new Set([high,low])].map(value=>`<text x="${left-8}" y="${y(value)+4}" text-anchor="end" fill="#786c63" font-size="11">${money(value)}</text>`).join('')}<text x="${left}" y="212" fill="#786c63" font-size="11">${escapeHtml(days[0].key)}</text><text x="${right}" y="212" text-anchor="end" fill="#786c63" font-size="11">${escapeHtml(days.at(-1).key)}</text></svg>`;
}

function tradeFilters() {
  return new URLSearchParams({stock:element('trade-stock').value, side:element('trade-side').value,
    month:element('trade-month').value});
}

async function loadTrades() {
  const request = ++ledgerRequest;
  const filter = tradeFilters();
  filter.set('offset', pageOffset);
  filter.set('limit', pageSize);
  element('trade-table').innerHTML = '<p class="loading">Loading trades…</p>';
  element('prev').disabled = element('next').disabled = true;
  try {
    const {trades, total} = await api(`/runs/${displayedRun}/trades?${filter}`);
    if (request !== ledgerRequest) return;
    pageRows = trades;
    const historicalSlippage = result.config.slippageBps > 0;
    element('trade-table').innerHTML = trades.length ? table(['Stock','Date','Side','Qty','Entry (IST)','Exit (IST) / reason','Fees',...(historicalSlippage?['Slippage']:[]),'Net'], trades.map((trade,index) => [
      `<button type="button" class="trade-link" data-trade="${index}" aria-label="Inspect trade ${trade.id} for ${escapeHtml(trade.symbol)}">${escapeHtml(trade.symbol)}</button>`,
      escapeHtml(trade.date), trade.side === 'BUY' ? 'Long' : 'Short', count.format(trade.qty),
      `${escapeHtml(trade.entryTime)} · ${money(trade.entryPrice)}`,
      `${escapeHtml(trade.exitTime)} · ${money(trade.exitPrice)}<small class="ledger-exit-reason">${escapeHtml(exitReasonLabel(trade.exitReason))}</small>`,
      money(trade.fees), ...(historicalSlippage?[money(trade.slippage)]:[]), `<strong class="${signClass(trade.net)}">${money(trade.net)}</strong>`
    ])) : '<p class="loading">No matching trades.</p>';
    element('trade-count').textContent = total ? `${count.format(pageOffset+1)}–${count.format(pageOffset+trades.length)} of ${count.format(total)} trades` : '0 trades';
    element('prev').disabled = pageOffset === 0;
    element('next').disabled = pageOffset + trades.length >= total;
  } catch (error) {
    if (request === ledgerRequest) element('trade-table').textContent = error.message;
  }
}

function details(items) {
  return `<div class="settings-grid">${items.map(([name,value]) => `<div><span>${escapeHtml(name)}</span>${escapeHtml(value)}</div>`).join('')}</div>`;
}

function disposeSessionChart() {
  sessionObserver?.disconnect();
  sessionObserver = undefined;
  if (sessionChart) klinecharts.dispose('session-chart');
  sessionChart = undefined;
}

function registerSessionOverlays() {
  if (sessionOverlaysRegistered) return;
  klinecharts.registerIndicator({
    name:'EMA_VWAP_SESSION', shortName:'EMA / VWAP', series:'price', precision:2,
    figures:[
      {key:'ema', title:'EMA: ', type:'line', styles:()=>({color:'#a86a13', size:1.5})},
      {key:'vwap', title:'VWAP: ', type:'line', styles:()=>({color:'#3569ae', size:1.5})}
    ],
    calc: rows => rows.map(({ema,vwap})=>({ema,vwap})),
    createTooltipDataSource: ({kLineDataList, crosshair}) => {
      const bar = kLineDataList[crosshair.dataIndex] ?? kLineDataList.at(-1);
      if (!bar) return {name:'',calcParamsText:'',icons:[],values:[]};
      const {ema,vwap} = bar;
      const gap = ema - vwap;
      const signed = (value,digits) => `${value > 0 ? '+' : ''}${value.toFixed(digits)}`;
      const values = [
        {title:'EMA: ',value:{text:ema.toFixed(2),color:'#895908'}},
        {title:'VWAP: ',value:{text:vwap.toFixed(2),color:'#3569ae'}},
        {title:'EMA − VWAP: ',value:`${signed(gap,2)} pts`},
        {title:'Gap: ',value:vwap ? `${signed(100 * gap / vwap,4)}%` : '—'}
      ];
      return {name:'',calcParamsText:'',icons:[],values};
    }
  });
  klinecharts.registerOverlay({
    name:'emaVwapFill', totalStep:1, needDefaultPointFigure:false,
    needDefaultXAxisFigure:false, needDefaultYAxisFigure:false,
    createPointFigures: ({coordinates,overlay,bounding}) => {
      const {x,y} = coordinates[0];
      const {label,color} = overlay.extendData;
      return [
        {type:'circle', attrs:{x,y,r:5}, styles:{color,borderColor:'#fff',borderSize:2,style:'stroke_fill'}, ignoreEvent:true},
        {type:'text', attrs:{x:x>bounding.width-58?x-8:x+8,y:Math.max(12,y+(label==='Entry'?18:-18)),text:label,align:x>bounding.width-58?'right':'left',baseline:'middle'},
          styles:{color:'#fff',backgroundColor:color,size:11,paddingLeft:4,paddingRight:4,paddingTop:2,paddingBottom:2,borderRadius:3},ignoreEvent:true}
      ];
    }
  });
  sessionOverlaysRegistered = true;
}

async function loadSessionChart(runId, trade) {
  const request = ++sessionRequest;
  const target = element('session-chart');
  const status = element('session-status');
  const legend = element('session-legend');
  disposeSessionChart();
  target.hidden = legend.hidden = true;
  status.textContent = 'Loading the session chart…';
  try {
    const data = await api(`/runs/${runId}/trades/${trade.id}/chart`);
    if (request !== sessionRequest || !element('trade-dialog').open) return;
    if (typeof klinecharts === 'undefined') throw new Error('The chart library could not load. Refresh the page and try again.');
    registerSessionOverlays();
    target.hidden = false;
    sessionChart = klinecharts.init('session-chart', {locale:'en-US', timezone:'Asia/Kolkata'});
    if (!sessionChart) throw new Error('The session chart could not be displayed.');
    sessionChart.createIndicator('EMA_VWAP_SESSION', true, {id:'candle_pane'});
    sessionChart.applyNewData(data.bars);
    sessionChart.setOffsetRightDistance(12);
    sessionChart.setBarSpace(Math.max(1, Math.min(12,(target.clientWidth-72)/data.bars.length)));
    for (const [label,time,price,color] of [['Entry',trade.entryTime,trade.entryPrice,'#26725a'],['Exit',trade.exitTime,trade.exitPrice,'#ae3342']]) {
      const bar = data.bars.find(candle => candle.time === time);
      if (bar) sessionChart.createOverlay({name:'emaVwapFill',lock:true,points:[{timestamp:bar.timestamp,value:price}],extendData:{label,color}});
    }
    sessionObserver = new ResizeObserver(() => sessionChart?.resize());
    sessionObserver.observe(target);
    element('session-title').textContent = `${data.date} session · ${data.timeframe}-minute candles`;
    status.textContent = 'Times in IST. Drag to pan or scroll to zoom.';
    legend.innerHTML = `<span class="session-ema">━ EMA ${data.emaPeriod}</span><span class="session-vwap">━ VWAP</span><span class="positive">● Entry ${escapeHtml(trade.entryTime)} · ${money(trade.entryPrice)}</span><span class="negative">● Exit ${escapeHtml(trade.exitTime)} · ${money(trade.exitPrice)}</span>`;
    legend.hidden = false;
  } catch (error) {
    if (request !== sessionRequest || !element('trade-dialog').open) return;
    disposeSessionChart();
    target.hidden = true;
    status.textContent = error.message;
  }
}

function inspectTrade(trade) {
  element('trade-title').textContent = `${trade.symbol} · Trade ${trade.id}`;
  element('session-title').textContent = `${trade.date} session`;
  element('session-exit-reason').textContent = `Exit reason: ${exitReasonLabel(trade.exitReason)}`;
  element('trade-detail').innerHTML = details([
    ['Date / side',`${trade.date} · ${trade.side === 'BUY'?'Long':'Short'}`], ['Quantity',count.format(trade.qty)],
    ['Entry (IST)',`${trade.entryTime} · ${money(trade.entryPrice)}`], ['Exit (IST)',`${trade.exitTime} · ${money(trade.exitPrice)}`],
    ['Target',money(trade.targetPrice)], ['Signal bar (IST)',trade.signalTime],
    ['Signal open / close',`${money(trade.signalOpen)} / ${money(trade.signalClose)}`],
    ['Signal EMA / VWAP',`${money(trade.entryEma9)} / ${money(trade.entryVwap)}`], ['Signal spread',`${trade.entrySpreadPct}%`],
    ['Exit EMA / VWAP',`${money(trade.exitEma9)} / ${money(trade.exitVwap)}`], ['Gross P&L',money(trade.grossPnl)],
    ...[['Brokerage','brokerage'],['STT','stt'],['Exchange','exchange'],['IPFT','ipft'],['SEBI','sebi'],['Stamp duty','stamp'],['GST','gst'],['Total fees','fees'],...(result.config.slippageBps>0?[['Slippage','slippage']]:[]),['Net P&L','net']].map(([name,key]) => [name,money(trade[key])])
  ]);
  element('trade-dialog').showModal();
  void loadSessionChart(displayedRun, trade);
}

async function openResult(id) {
  const request = ++resultRequest;
  element('result-error').textContent = '';
  const report = await api(`/runs/${id}/result`);
  if (request !== resultRequest) return;
  result = report;
  displayedRun = id;
  element('saved-runs').value = id;
  element('empty-state').hidden = true;
  element('result-content').hidden = false;
  const {config,summary} = report;
  element('result-title').textContent = config.stocks.length === 1 ? config.stocks[0] : `${config.stocks.length} stocks`;
  const historicalSlippage = config.slippageBps > 0;
  const costLabel = historicalSlippage ? 'After fees and slippage' : 'After trading fees';
  element('result-meta').textContent = `${config.startDate} to ${config.endDate} · ${config.timeframe}-minute candles · EMA ${config.emaPeriod}${historicalSlippage?` · ${config.slippageBps} bps slippage per side`:''}`;
  element('curve-cost-label').textContent = costLabel;
  const metrics = [
    ['Net P&L',money(summary.net),costLabel,signClass(summary.net)],
    ['Gross P&L',money(summary.gross),'Before trading costs',signClass(summary.gross)],
    ['Trades',count.format(summary.trades),`${summary.winRate.toFixed(2)}% wins after costs`],
    ['Trading fees',money(summary.fees),'Brokerage, exchange fees and taxes']
  ];
  if (historicalSlippage) metrics.push(
    ['Net after fees',money(summary.netBeforeSlippage),'Before slippage',signClass(summary.netBeforeSlippage)],
    ['Slippage',money(summary.slippage),`${config.slippageBps} bps per side assumed`]
  );
  element('metrics').innerHTML = metrics.map(([label,value,description,css='']) => `<div class="metric"><span>${label}</span><strong class="${css}">${value}</strong><small>${description}</small></div>`).join('');
  drawCurve(report.days);
  drawBreakdown();
  element('settings').innerHTML = details([
    ...Object.entries(config).filter(([name]) => name !== 'slippageBps' || historicalSlippage)
      .map(([name,value]) => [name === 'slippageBps' ? 'Slippage per side (bps)' : settingsLabels[name] || 'Stocks',Array.isArray(value)?value.join(', '):value]),
    ['One-minute candles tested',count.format(report.inputs.reduce((total,input)=>total+input.candles,0))],
    ['Strategy version (SHA-256)',report.engineSHA256],
    ...report.inputs.map(input => [`${input.symbol} input SHA-256`,input.sha256])
  ]);
  for (const [control, empty, values] of [['trade-stock','All stocks',config.stocks],['trade-month','All months',report.months.map(month=>month.key)]]) {
    element(control).innerHTML = `<option value="">${empty}</option>` + values.map(value=>`<option>${escapeHtml(value)}</option>`).join('');
  }
  element('trade-side').value = '';
  pageOffset = 0;
  await loadTrades();
}

function reportError(error) { element('result-error').textContent = error.message; }

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (activeRun || submitting || !selectedStocks.size) return;
  submitting = true;
  updateControls();
  element('form-error').textContent = element('result-error').textContent = '';
  try {
    const job = await api('/runs', readSettings());
    activeRun = job.id;
    showProgress(job);
    void pollRun();
  } catch (error) {
    element('form-error').textContent = error.message;
  } finally {
    submitting = false;
    updateControls();
  }
});
form.addEventListener('input', updateControls);
element('reset').onclick = () => { if (options?.stocks.length) applySettings(options.defaults); };
element('select-all').onclick = () => { if (options) { selectedStocks = new Set(options.stocks.map(stock => stock.symbol)); drawStocks(); } };
element('clear-stocks').onclick = () => { if (options) { selectedStocks.clear(); drawStocks(); } };
element('stock-search').oninput = () => { if (options) drawStocks(); };
element('stock-list').onchange = ({target}) => { if (target.checked) selectedStocks.add(target.value); else selectedStocks.delete(target.value); updateControls(); };
element('saved-runs').onchange = ({target}) => { if (target.value) void openResult(target.value).catch(reportError); };
element('refresh-runs').onclick = () => void refreshRuns().catch(reportError);
element('retry-status').onclick = () => void pollRun();
element('use-settings').onclick = () => {
  if (options) {
    applySettings(result.config);
    form.scrollIntoView({block:'start'});
  }
};
element('breakdown-mode').onchange = drawBreakdown;
for (const id of ['trade-stock','trade-side','trade-month']) element(id).onchange = () => { pageOffset=0; void loadTrades(); };
element('prev').onclick = () => { pageOffset = Math.max(0,pageOffset-pageSize); void loadTrades(); };
element('next').onclick = () => { pageOffset += pageSize; void loadTrades(); };
element('export').onclick = () => { window.location.assign(`${base}/runs/${displayedRun}/export.csv?${tradeFilters()}`); };
element('trade-table').onclick = event => {
  const button = event.target.closest('[data-trade]');
  if (button) inspectTrade(pageRows[Number(button.dataset.trade)]);
};
element('close-trade').onclick = () => element('trade-dialog').close();
element('trade-dialog').addEventListener('close', () => {
  sessionRequest++;
  disposeSessionChart();
});

async function start() {
  try {
    options = await api('/options');
    for (const name of ['startDate','endDate']) {
      form.elements[name].min = options.start;
      form.elements[name].max = options.end;
    }
    element('coverage').textContent = `${options.start} to ${options.end}`;
    element('coverage-detail').textContent = `${options.stocks.length} of 50 stocks with audited minute data`;
    element('select-all').disabled = !options.ready;
    if (options.stocks.length) applySettings(options.defaults);
    else element('form-error').textContent = 'No stocks have complete data in this archive.';
    if (options.activeRun) {
      activeRun = options.activeRun;
      updateControls();
      void pollRun();
    }
  } catch (error) {
    element('coverage').textContent = 'Archive unavailable';
    element('form-error').textContent = error.message;
  }
  const runs = await refreshRuns();
  if (!activeRun && runs.length) await openResult(runs[0].id);
}
void start().catch(reportError);
