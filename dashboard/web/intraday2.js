'use strict';

const root = document.querySelector('#settings');
const presetsNode = document.querySelector('#presets');
const reportNode = document.querySelector('#report');
const historyNode = document.querySelector('#history');
const historyPanel = document.querySelector('#history-panel');
const paperNode = document.querySelector('#paper');
const paperHistoryNode = document.querySelector('#paper-history');
const pageNames = {backtest: 'Backtest', 'backtest-history': 'Backtest history',
  papertrade: 'Papertrade', 'papertrade-history': 'Papertrade history'};
let page, paperTimer, paperOffset;
const statusNode = document.querySelector('#status');
const esc = value => String(value ?? '').replace(/[&<>"']/g, char =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[char]);
const fmt = new Intl.NumberFormat('en-IN', {maximumFractionDigits: 2});
const money = value => 'â‚¹' + fmt.format(value);
const percent = value => fmt.format(value) + '%';
const configDrafts = new Map();
let options, preset, activeRun, reportId, reportOffset, reportSymbol, historyOffset;
let viewVersion = 0;
let reportVersion = 0;
let chartVersion = 0;
let tradeChartObserver;
let lastUpstoxCheck = '';
const pendingRelease = 'This preset is available to preview. Backtests and paper trading require the updated Trader server.';

function message(text, isError = false) {
  statusNode.textContent = text;
  statusNode.classList.toggle('error', isError);
}

async function api(path, body) {
  const response = await fetch('/api/intraday2/' + path, body ? {method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Trader-Request': 'local-ui'},
    body: JSON.stringify(body)} : undefined);
  const json = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(json.detail) ? json.detail.map(item =>
      `${item.loc?.at(-1) === 'body' ? '' : (item.loc?.at(-1) || '') + ' Â· '}${item.msg}`).join(' ') : json.detail;
    if (response.status === 401) {
      const error = new Error('Sign in through the Trader workspace, then reopen Intraday2.');
      error.signIn = true;
      throw error;
    }
    if (response.status === 404 && path === 'options') {
      throw new Error('Intraday2 is awaiting deployment on the production Trader server.');
    }
    throw new Error(detail || 'The production service could not complete the request.');
  }
  return json;
}

function selectField(name, label, values, config, wide = false) {
  const choices = Object.entries(values).map(([value, text]) =>
    `<option value="${esc(value)}" ${String(config[name]) === value ? 'selected' : ''}>${esc(text)}</option>`).join('');
  return `<label class="field ${wide ? 'wide' : ''}"><span>${esc(label)}</span><select name="${name}">${choices}</select></label>`;
}

function inputField(name, label, type, config, attrs = '') {
  return `<label class="field"><span>${esc(label)}</span><input required name="${name}" type="${type}" value="${esc(config[name])}" ${attrs}></label>`;
}

function checkField(name, value, label) {
  return `<label class="checkbox"><input type="checkbox" name="${name}" ${value ? 'checked' : ''}>${esc(label)}</label>`;
}

const modes = {orb_supertrend: 'ORB + VWAP + Supertrend', open_volatile: 'Open Volatile'};
const strategyFields = {
  open_volatile: [['s5TargetPct','Target (%)',.1,99], ['s5SlPct','Fixed stop loss (%)',.01,99]],
  orb_supertrend: [['orbMins','ORB window (min)',5,60,1], ['s2TargetPct','Target (%)',.1],
    ['s2SlPct','Fixed stop loss (%)',.1,99], ['stPeriod','Supertrend period',3,30,1], ['stMult','Supertrend multiplier',1,10]]
};

function readSettings() {
  const config = {...defaults()};
  for (const name of Object.keys(config)) {
    const field = root.elements.namedItem(name);
    if (!field) continue;
    config[name] = field.type === 'checkbox' ? field.checked :
      typeof config[name] === 'number' ? (field.value === '' ? '' : Number(field.value)) : field.value;
  }
  config.stocks = [...root.querySelectorAll('[name="stock"]:checked')].map(field => field.value);
  return config;
}

function defaults() {
  const stocks = options.stocks;
  const range = dateRange(stocks);
  return {...options.presets[preset].settings, stocks,
    fromDate: range.from, toDate: range.to, preset};
}

function dateRange(stocks) {
  const covered = stocks.map(stock => options.coverage[stock]).filter(Boolean);
  return {
    from: covered.map(pair => pair[0]).sort().at(-1) || options.fromDate,
    to: covered.map(pair => pair[1]).sort()[0] || options.toDate,
  };
}

function renderSettings(config) {
  const numeric = (name, title, min, max, step = 'any') => inputField(name, title, 'number', config,
    `min="${min}" ${max === undefined ? '' : `max="${max}"`} step="${step}"`);
  const select = (name, label, values, wide) => selectField(name, label, values, config, wide);
  const dateAttrs = `min="${esc(options.fromDate)}" max="${esc(options.toDate)}"`;
  const stocks = new Set(config.stocks);
  root.innerHTML = `
    <section class="panel">
      <div class="section-head"><h2>Universe and scanner</h2><span id="stock-count"></span></div>
      <div class="fields">
        ${select('universeFilter','Automated stock selection', config.universeFilter === 'fifo'
          ? {fifo:'First qualifying ORB signals (FIFO)'}
          : {top1_gap:'Top 1 gap up & down', top2_gap:'Top 2 gap up & down', top5_gap:'Top 5 gap up & down'}, true)}
        <div id="fifo-fields" class="field wide">${numeric('fifoCount','Max FIFO stocks per day',1,50,1)}</div>
        ${select('fifoTieBreak','Simultaneous signal order',{symbol:'Alphabetical symbol',universe:'Configured universe order'},true)}
        <div id="gap-fields" class="field wide">
          ${select('gapTiming','Gap check',{entry_start:'At entry start', open_915:'At market open (09:15)'})}
          ${select('rvolMode','Volume filter',{opt_a:'Min relative volume + gap', opt_b:'Gap Ã— relative volume',
            opt_c1:'Min session volume + gap', opt_c2:'Top volume and gap', off:'Gap only'})}
          <div id="volume-field">${numeric('minRvol','Minimum volume threshold',0)}</div>
          ${checkField('rescan3m',config.rescan3m,'Rescan every 3 minutes if no stocks qualify')}
        </div>
      </div>
      <details class="stock-box"><summary>Choose Nifty 50 stocks</summary>
        <div class="actions"><button type="button" data-command="all">Select all</button><button type="button" data-command="none">Clear selection</button></div>
        <div class="stocks">${options.stocks.map(symbol => `<label class="checkbox"><input type="checkbox"
          name="stock" value="${esc(symbol)}" ${stocks.has(symbol) ? 'checked' : ''}>${esc(symbol)}</label>`).join('')}</div>
      </details>
    </section>
    <section class="panel"><div class="section-head"><h2>Session and candles</h2></div><div class="fields">
      ${inputField('fromDate','From date','date',config,dateAttrs)}
      ${inputField('toDate','To date','date',config,dateAttrs)}
      ${select('timeframeMins','Candle timeframe',{1:'1 minute',3:'3 minutes',5:'5 minutes',10:'10 minutes',15:'15 minutes'})}
      ${select('indicatorHistory','Indicator history',{carry:'Carry prior-session history',session:'Initialize each session (friend exports)'},true)}
      ${numeric('slippagePct','Slippage (% per side)',0,99.99)}
      ${select('entryFillMode','Entry fill price',{next_open:'Next candle open after confirmation',ocl3:'Legacy: average of signal open, close and low',close:'Legacy: signal candle close',hlc3:'Legacy: average of signal high, low and close'},true)}
    </div></section>
    <section class="panel"><div class="section-head"><h2>Strategy engine</h2>
      <button type="button" data-command="reset">Reset defaults</button></div><div class="fields">
      ${inputField('entryStart','Entry start (IST)','time',config,'min="09:15" max="15:14"')}
      ${inputField('entryEnd','Entry end (IST)','time',config,'min="09:15" max="15:14"')}
      ${select('exitMode','Stop and target exits',{strict_close:'Candle close',wick_touch:'Intrabar high / low touch'},true)}
    </div>
    ${config.strategy === 'orb_supertrend' ? select('s2SlMode','ORB stop mode',{st_flip:'Supertrend flip + protective stop',fixed_pct:'Fixed percentage stop'}) + select('stAtrMode','Supertrend ATR',{rma:'Wilder smoothing (version 4)',sma:'Rolling average (legacy)'}) : ''}
    ${Object.entries(strategyFields).map(([strategy, fields]) => `<div class="fields" data-strategy-fields="${strategy}">
      ${fields.map(args => numeric(...args)).join('')}</div>`).join('')}
    </section>
    <section class="panel"><div class="section-head"><h2>Capital and sizing</h2></div><div class="fields">
      ${numeric('capital','Base capital (â‚¹)',5000,1000000000)}
      ${config.referenceVersion === 'v4' ? '<p class="field wide">Each new variant uses a separate total capital budget, split across its selected stock slots in both paper trading and backtests.</p>' : select('gapCapitalMode','Gap ORB capital allocation',{equal_slots:'Split across selected gap slots',per_stock:'Full configured budget per gap stock (reference bot)'},true)}
      ${numeric('maxTradesPerDay','Max trades per stock/day',1,10,1)}
      ${select('sizingMode','Sizing',{mis_5x:'5Ã— MIS full margin',cash_1x:'1Ã— cash equity',risk_pct:'Fixed risk per trade'},true)}
      <div id="risk-field" class="field wide">${numeric('riskPct','Risk per trade (%)',.1,20)}</div>
      <div class="field wide">${checkField('compounded',config.compounded,'Compound equity between trades')}</div>
    </div></section>
    <button class="primary" type="submit">Run backtest</button>`;
  root.hidden = false;
  updateFields();
}

function setFieldsVisible(group, visible) {
  group.hidden = !visible;
  for (const input of group.querySelectorAll('input, select')) input.disabled = !visible;
}

function updateFields() {
  const fields = root.elements;
  if (!fields.namedItem('universeFilter')) return;
  const strategy = options.presets[preset].settings.strategy;
  for (const name of ['entryFillMode','gapCapitalMode']) {
    const field = fields.namedItem(name);
    if (field) field.disabled = strategy === 'open_volatile';
  }
  const universe = fields.namedItem('universeFilter').value;
  const volume = fields.namedItem('rvolMode').value;
  const useGap = universe.startsWith('top');
  for (const group of root.querySelectorAll('[data-strategy-fields]'))
    setFieldsVisible(group, group.dataset.strategyFields === strategy);
  setFieldsVisible(root.querySelector('#fifo-fields'), universe === 'fifo');
  setFieldsVisible(root.querySelector('#gap-fields'), useGap);
  setFieldsVisible(root.querySelector('#volume-field'), useGap && ['opt_a','opt_c1'].includes(volume));
  root.querySelector('#volume-field span').textContent = volume === 'opt_c1' ? 'Minimum volume (shares)' : 'Minimum RVOL';
  setFieldsVisible(root.querySelector('#risk-field'), fields.namedItem('sizingMode').value === 'risk_pct');
  const checked = [...root.querySelectorAll('[name="stock"]:checked')].map(field => field.value);
  const range = dateRange(checked);
  for (const name of ['fromDate', 'toDate']) {
    fields[name].min = range.from;
    fields[name].max = range.to;
  }
  root.querySelector('#stock-count').textContent = `${checked.length} selected`;
  root.querySelector('[type="submit"]').disabled = Boolean(activeRun) || !checked.length ||
    !options.serverPresets.has(preset);
}

function isVolatile(key = preset) {
  return options.presets[key].settings.strategy === 'open_volatile';
}

function presetName(key) {
  return options.presets[key].name;
}

async function showPreset() {
  if (preset && page === 'backtest') configDrafts.set(preset, readSettings());
  const [next, nextPage] = location.hash.slice(1).split('/');
  const archived = options.archivedPresets.includes(next);
  preset = options.featuredPresets.includes(next) || archived ? next : options.featuredPresets[0];
  page = archived ? (nextPage === 'backtest-history' ? 'backtest-history' : 'papertrade-history') : (Object.hasOwn(pageNames, nextPage) ? nextPage : 'backtest');
  const version = ++viewVersion;
  clearTimeout(paperTimer);
  reportId = null;
  reportNode.hidden = true;
  root.hidden = true;
  historyPanel.hidden = page !== 'backtest-history';
  paperNode.hidden = page !== 'papertrade';
  paperHistoryNode.hidden = page !== 'papertrade-history';
  historyOffset = paperOffset = 0;
  presetsNode.innerHTML = options.featuredPresets.map(key =>
    `<a href="#${key}/${page}" ${key === preset ? 'aria-current="page"' : ''}>${esc(presetName(key))}</a>`).join('') + (options.archivedPresets.length ? '<details><summary>Archived history</summary>' + options.archivedPresets.map(key => `<a href="#${key}/papertrade-history">${esc(presetName(key))}</a>`).join('') + '</details>' : '');
  document.querySelector('#strategy-summary').textContent = options.presets[preset].summary;
  document.querySelector('#strategy-pages').innerHTML = Object.entries(pageNames).filter(([key]) => !archived || key.endsWith('-history')).map(([key, name]) =>
    `<a href="#${preset}/${key}" ${key === page ? 'aria-current="page"' : ''}>${name}</a>`).join('');
  if (!activeRun) message('');
  try {
    if (!options.serverPresets.has(preset)) {
      historyPanel.hidden = paperNode.hidden = paperHistoryNode.hidden = true;
      if (page === 'backtest') renderSettings(configDrafts.get(preset) || defaults());
      message(pendingRelease);
      return;
    }
    if (page === 'backtest') {
      renderSettings(configDrafts.get(preset) || defaults());
      if (!options.stocks.length) message('No one-minute stock history is available in PostgreSQL.');
    } else if (page === 'backtest-history') {
      historyNode.textContent = 'Loading backtestsâ€¦';
      await showHistory(version);
    } else if (page === 'papertrade') {
      paperNode.textContent = 'Loading paper tradingâ€¦';
      await showPaper(version);
    } else {
      paperHistoryNode.textContent = 'Loading paper sessionsâ€¦';
      await showPaperHistory(version);
    }
  } catch (error) { if (viewVersion === version) message(error.message, true); }
}

function chartButton(symbol, day) {
  return `<button type="button" data-chart-symbol="${esc(symbol)}" data-chart-day="${esc(day)}">${esc(symbol)}</button>`;
}

function sessionDetail(session) {
  if (!session) return '<p>No session recorded today.</p>';
  const rows = session.trades.map(trade => [chartButton(trade.symbol, session.day), esc(trade.side), esc(trade.entryTime),
    money(trade.entryPrice), esc(trade.exitTime), money(trade.exitPrice), trade.qty, money(trade.grossPnl),
    money(trade.charges), money(trade.netPnl), esc(trade.exitReason)]);
  const positions = session.positions.map(trade =>
    [chartButton(trade.symbol, session.day), esc(trade.side), esc(trade.entryTime), money(trade.entryPrice), trade.qty, money(trade.slPrice), money(trade.target)]);
  const equity = [session.config.capital];
  for (const trade of session.trades) equity.push(equity.at(-1) + trade.netPnl);
  return `<p>${esc(session.status)} Â· ${session.summary.trades} closed Â· ${money(session.summary.net)} net P&L</p>
    <div class="metrics">${[['Starting capital', session.config.capital], ['Realized equity', session.summary.equity],
      ['Net P&L', session.summary.net], ['Charges', session.summary.charges]].map(([label, value]) =>
      `<div class="metric"><small>${label}</small><strong>${money(value)}</strong></div>`).join('')}</div>
    <h3>Realized equity curve</h3>
    <canvas class="chart" width="860" height="164" aria-label="Realized equity curve" data-equity="${esc(JSON.stringify(equity))}"></canvas>
    ${positions.length ? '<h3>Open positions</h3>' + table(['Stock','Side','Entry time','Entry','Shares','Stop','Target'], positions) : ''}
    <h3>Paper order book Â· Closed trades</h3>
    ${table(['Stock','Side','Entry time','Entry','Exit time','Exit','Shares','Gross P&L','Charges','Net P&L','Exit reason'], rows)}`;
}

async function showPaper(version = viewVersion) {
  const data = await api(`paper?preset=${preset}`);
  if (version !== viewVersion) return;
  let form = paperNode.querySelector('form');
  const selected = new Set(form ? [...form.querySelectorAll('input:checked')].map(field => field.value) :
    data.config?.stocks || options.paperStocks);
  const selectedChart = paperNode.querySelector('[data-live-chart-stock]')?.value;
  const stopSettings = {...options.presets[preset].settings, ...data.config,
    s2SlMode: form?.elements.namedItem('s2SlMode')?.value || data.config?.s2SlMode || 'st_flip',
    s2SlPct: form?.elements.namedItem('s2SlPct')?.value || data.config?.s2SlPct || .7};
  paperNode.innerHTML = `<div class="section-head"><h2>Papertrade</h2><span>${data.enabled ? 'Scheduled' : 'Stopped'}</span></div>
    <p>Preparation starts at 09:00 IST; gap selection begins at 09:14 and immediate entries at 09:15. ${data.preflight ? 'Preparation: ' + esc(data.preflight.status) + ' · checked ' + esc(data.preflight.checkedAt) + ' · quotes ' + esc(data.preflight.quoteStocks ?? 0) + '/' + esc(data.preflight.expectedStocks) + ' · history ' + esc(data.preflight.historyStocks ?? 0) + '/' + esc(data.preflight.expectedStocks) : 'Waiting for the morning preparation window.'}</p>
    ${isVolatile() ? '<p>Paper uses observed quotes, locks the basket from 09:14:00 and exits at a 0.7% target or 0.25% fixed stop from entry. No time-based stop applies. Each tab has an independent total budget, split equally across four fixed stock slots. Exits use fresh observed quotes; fills retain their quote evidence.</p>' : ''}
    <p>Automatic weekday start at 09:15 IST · stop new entries and square off at 15:15 IST. Stock picking is automatic within your selected Nifty 50 universe. Independent total capital per session is ${money(data.config?.capital ?? options.presets[preset].settings.capital)}, split across 4 slots. Each stock receives one quarter of this budget before 5x sizing; unused slots remain unallocated.</p>
    <div class="actions"><button type="button" data-check-upstox ${data.tokenSaved ? '' : 'disabled'}>Check Upstox</button>
      <span data-upstox-status role="status">${esc(lastUpstoxCheck)}</span></div>
    ${!data.tokenSaved ? '<p>Refresh the shared Upstox market-data token in Trader to start a session.</p>' : ''}
    ${!data.enabled ? `<form><details class="stock-box"><summary>Choose Nifty 50 stocks</summary><div class="stocks">
      ${options.paperStocks.map(stock => `<label class="checkbox"><input type="checkbox" value="${esc(stock)}"
      ${selected.has(stock) ? 'checked' : ''}>${esc(stock)}</label>`).join('')}</div></details>
      ${!isVolatile() ? '<div class="fields">' + selectField('s2SlMode','ORB stop mode',{st_flip:'Supertrend flip + protective stop',fixed_pct:'Fixed percentage stop'},stopSettings) + inputField('s2SlPct','Fixed stop loss (%)','number',stopSettings,'min="0.1" max="99" step="0.1"') + '</div>' : ''}
      <button class="primary" type="submit" ${!data.tokenSaved || !options.paperStocks.length || data.session ? 'disabled' : ''}>Enable daily auto-start</button>
      ${data.session ? '<p>A session is already recorded for today. You can enable it again on the next trading day.</p>' : ''}</form>`
      : `<p>${data.config.stocks.length} selected stocks. Stop disables new entries and leaves existing exits active.</p>
      ${!isVolatile() ? `<p>ORB stop: ${data.config.s2SlMode === 'fixed_pct' ? 'fixed ' + esc(data.config.s2SlPct) + '%' : 'Supertrend flip + protective stop'}.</p>` : ''}
      <button type="button" data-paper-stop>Stop new entries</button>`}
    <h3>Today Â· ${esc(data.day)} IST</h3>
    ${data.config?.stocks.length ? `<div class="section-head ledger-head">
      <label>Stock <select data-live-chart-stock>${data.config.stocks.map(stock =>
        `<option value="${esc(stock)}" ${stock === selectedChart ? 'selected' : ''}>${esc(stock)}</option>`).join('')}</select></label>
      <button type="button" data-live-chart-day="${esc(data.day)}">Session chart</button></div>` : ''}
    ${sessionDetail(data.session)}`;
  drawEquity(paperNode);
  clearTimeout(paperTimer);
  if (data.enabled || data.session?.status === 'running') {
    paperTimer = setTimeout(() => showPaper(version).catch(error => {
      if (version === viewVersion) message(error.message, true);
    }), 15000);
  }
}

async function showPaperHistory(version = viewVersion) {
  const data = await api(`paper/history?preset=${preset}&offset=${paperOffset}`);
  if (version !== viewVersion) return;
  paperHistoryNode.innerHTML = `<h2>Papertrade history</h2>${data.runs.map(session =>
    `<details><summary>${esc(session.day)} Â· ${esc(session.status)} Â· ${money(session.summary.net)}</summary>${sessionDetail(session)}</details>`
  ).join('') || '<p>No paper sessions recorded for this strategy.</p>'}
  ${data.total > 20 ? pagination(paperOffset, 20, data.total, 'paper') : ''}`;
  drawEquity(paperHistoryNode);
}

paperNode.addEventListener('submit', async event => {
  event.preventDefault();
  const stocks = [...event.target.querySelectorAll('input:checked')].map(field => field.value);
  if (!stocks.length) return message('Select at least one stock.', true);
  const version = viewVersion;
  const button = event.submitter;
  button.disabled = true;
  try {
    const settings = isVolatile() ? {} : {
      s2SlMode: event.target.elements.namedItem('s2SlMode').value,
      s2SlPct: Number(event.target.elements.namedItem('s2SlPct').value)
    };
    await api('paper/start', {preset, stocks, ...settings});
    if (version === viewVersion) { message('Paper trading enabled.'); await showPaper(version); }
  } catch (error) { if (version === viewVersion) message(error.message, true); }
  finally { button.disabled = false; }
});
paperNode.addEventListener('click', async event => {
  if (event.target.hasAttribute('data-check-upstox')) {
    event.target.disabled = true;
    lastUpstoxCheck = 'Checking the shared Upstox connectionâ€¦';
    paperNode.querySelector('[data-upstox-status]').textContent = lastUpstoxCheck;
    try {
      const check = await api('paper/upstox');
      lastUpstoxCheck = `Upstox connected Â· ${check.symbol} Â· ${check.candles} candles returned`;
    } catch (error) {
      lastUpstoxCheck = error.message;
    } finally {
      event.target.disabled = false;
      const status = paperNode.querySelector('[data-upstox-status]');
      if (status) status.textContent = lastUpstoxCheck;
    }
    return;
  }
  if (event.target.dataset.liveChartDay) {
    openChart(`paper/chart?preset=${preset}`, paperNode.querySelector('[data-live-chart-stock]').value,
      event.target.dataset.liveChartDay);
    return;
  }
  if (!event.target.hasAttribute('data-paper-stop')) return;
  const version = viewVersion;
  event.target.disabled = true;
  try {
    await api('paper/stop', {preset});
    if (version === viewVersion) { message('New paper entries disabled.'); await showPaper(version); }
  } catch (error) { if (version === viewVersion) message(error.message, true); }
  finally { event.target.disabled = false; }
});
paperHistoryNode.addEventListener('click', event => {
  if (event.target.dataset.paperOffset === undefined) return;
  paperOffset = Number(event.target.dataset.paperOffset);
  showPaperHistory().catch(error => message(error.message, true));
});

async function showHistory(version = viewVersion) {
  const result = await api(`runs?preset=${encodeURIComponent(preset)}&offset=${historyOffset}`);
  if (viewVersion !== version) return;
  const rows = result.runs.map(run => {
    const config = run.config;
    const start = new Date(run.createdAt).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'});
    const detail = `${config.fromDate} to ${config.toDate} Â· ${config.stocks.length} stocks Â· ${config.timeframeMins} min`;
    const summary = run.summary ? `${fmt.format(run.summary.trades)} trades Â· ${money(run.summary.net)} net` :
      (run.error || `${run.completed} / ${config.stocks.length} stocks`);
    return `<div class="history-row"><div><strong>${esc(start)} IST</strong><p>${esc(detail)}</p><p>${esc(summary)}</p></div>
      ${run.status === 'complete' ? `<div class="actions"><button data-report="${run.id}">View report</button>
        <button data-restore="${run.id}">Load settings</button></div>` : esc(run.status)}</div>`;
  });
  historyNode.innerHTML = rows.join('') || '<p>Run a backtest to begin this presetâ€™s history.</p>';
  if (result.total > 20) historyNode.insertAdjacentHTML('beforeend',
    pagination(historyOffset,20,result.total,'history'));
}

function pagination(offset, size, total, kind) {
  return `<div class="actions"><button data-${kind}-offset="${Math.max(0, offset-size)}" ${offset===0?'disabled':''}>Previous</button>
    <span>${offset+1}â€“${Math.min(total,offset+size)} / ${total}</span>
    <button data-${kind}-offset="${offset+size}" ${offset+size>=total?'disabled':''}>Next</button></div>`;
}

function chart(canvas, points) {
  const context = canvas.getContext('2d');
  const width = canvas.width;
  const height = canvas.height;
  const minimum = Math.min(...points);
  const maximum = Math.max(...points);
  const span = maximum - minimum || 1;
  const x = i => 8 + i * (width - 16) / Math.max(points.length - 1, 1);
  const y = value => span === 1 && maximum === minimum ? height / 2 : height - 11 - (value - minimum) * (height - 22) / span;
  context.strokeStyle = '#ded9cc';
  context.beginPath();
  context.moveTo(8,y(points[0]));
  context.lineTo(width-8,y(points[0]));
  context.stroke();
  context.strokeStyle = points.at(-1) >= points[0] ? '#236348' : '#a62932';
  context.lineWidth = 2;
  context.beginPath();
  points.forEach((point, i) => i ? context.lineTo(x(i),y(point)) : context.moveTo(x(i),y(point)));
  if (points.length === 1) context.lineTo(width-8,y(points[0]));
  context.stroke();
}

function drawEquity(panel) {
  for (const canvas of panel.querySelectorAll('[data-equity]')) {
    chart(canvas, JSON.parse(canvas.dataset.equity));
  }
}

const chartDialog = document.querySelector('#trade-chart-dialog');
const candleNode = document.querySelector('#trade-chart');
chartDialog.addEventListener('close', () => {
  chartVersion++;
  tradeChartObserver?.disconnect();
  if (typeof klinecharts !== 'undefined') klinecharts.dispose(candleNode);
});

async function openChart(path, symbol, day) {
  const version = ++chartVersion;
  const status = document.querySelector('#trade-chart-status');
  const fills = document.querySelector('#trade-chart-fills');
  document.querySelector('#trade-chart-title').textContent = `${symbol} Â· ${day} Â· 1-minute candles`;
  candleNode.hidden = true;
  status.textContent = 'Loading session chart.';
  fills.textContent = '';
  chartDialog.showModal();
  try {
    const data = await api(`${path}${path.includes('?') ? '&' : '?'}${new URLSearchParams({symbol, day})}`);
    if (version !== chartVersion || !chartDialog.open) return;
    if (!data.bars.length) {
      status.textContent = 'No candles are available for this session.';
      return;
    }
    candleNode.hidden = false;
    const plot = klinecharts.init(candleNode, {locale:'en-US', timezone:'Asia/Kolkata'});
    plot.createIndicator('VOL');
    plot.applyNewData(data.bars);
    plot.setOffsetRightDistance(16);
    plot.setBarSpace(Math.max(1, Math.min(12, (candleNode.clientWidth - 75) / data.bars.length)));
    const labels = [];
    for (const fill of data.fills) {
      for (const [label, time, price] of [['Entry', fill.entryTime, fill.entryPrice], ['Exit', fill.exitTime, fill.exitPrice]]) {
        if (!time) continue;
        const stamp = time.slice(11,16);
        const bar = data.bars.find(candle => candle.time === stamp);
        if (bar) plot.createOverlay({name:'simpleAnnotation', lock:true, points:[{timestamp:bar.timestamp, value:price}], extendData:label});
        labels.push(`${fill.side} ${label} ${stamp} Â· ${money(price)}`);
      }
    }
    fills.textContent = labels.join(' | ');
    tradeChartObserver = new ResizeObserver(() => plot.resize());
    tradeChartObserver.observe(candleNode);
    status.textContent = 'Times in IST. Drag to pan or scroll to zoom.';
  } catch (error) {
    if (version === chartVersion) status.textContent = error.message;
  }
}

for (const panel of [paperNode, paperHistoryNode, reportNode]) {
  panel.addEventListener('click', event => {
    const button = event.target.closest('[data-chart-symbol]');
    if (!button) return;
    const path = panel === reportNode ? `runs/${reportId}/chart` : `paper/chart?preset=${preset}`;
    openChart(path, button.dataset.chartSymbol, button.dataset.chartDay);
  });
}

async function showReport(id, offset = 0, symbol = '') {
  const version = viewVersion;
  const requestVersion = ++reportVersion;
  const result = await api(`runs/${id}/result?offset=${offset}&symbol=${encodeURIComponent(symbol)}`);
  if (viewVersion !== version || reportVersion !== requestVersion) return;
  reportId = id;
  reportOffset = offset;
  reportSymbol = symbol;
  const m = result.summary;
  const config = result.config;
  const metrics = [
    ['Net P&L',money(m.net),`${percent(m.returnPct)} return`],
    ['Gross P&L',money(m.gross),`${money(m.charges)} charges`],
    ['Ending equity',money(m.equity),`${money(config.capital)} at start`],
    ['Win rate',percent(m.winRate),`${m.wins} wins Â· ${m.trades - m.wins} losses`],
    ['Profit factor',fmt.format(m.profitFactor),`${money(m.averageTrade)} per trade`],
    ['Max drawdown',percent(m.drawdown),money(m.drawdownAmount)],
  ];
  const metricCards = metrics.map(([label, value, detail], i) => `<div class="metric"><small>${label}</small>
    <strong class="${i === 0 ? (m.net >= 0 ? 'positive' : 'negative') : ''}">${value}</strong>
    <small>${detail}</small></div>`).join('');
  const breakdown = result.stocks.map(stock => [esc(stock.symbol), fmt.format(stock.trades), percent(stock.winRate),
    money(stock.gross), money(stock.charges), money(stock.net)]);
  const ledger = result.trades.map(trade => [chartButton(trade.symbol, trade.date),esc(trade.side),esc(trade.entryTime),money(trade.entryPrice),
    esc(trade.exitTime),money(trade.exitPrice), fmt.format(trade.qty), money(trade.slPrice),
    money(trade.charges), money(trade.netPnl),esc(trade.exitReason)]);
  reportNode.innerHTML = `<div class="section-head"><h2>Backtest results</h2>
    <a class="button" href="/api/intraday2/runs/${id}/trades.csv">Download trades CSV</a></div>
    <p class="report-meta">${esc(modes[config.strategy])} Â· ${esc(config.fromDate)} to ${esc(config.toDate)} Â·
    ${config.stocks.length} stocks Â· ${config.timeframeMins} min</p>
    <div class="metrics">${metricCards}</div><h3>Equity curve</h3>
    <canvas class="chart" width="860" height="164" aria-label="Equity from ${money(config.capital)} to ${money(m.equity)}"></canvas>
    <details><summary>Stock breakdown</summary>${table(['Stock','Trades','Win rate','Gross','Charges','Net P&L'],breakdown)}</details>
    <div class="section-head ledger-head"><h3>Trade ledger</h3><label>Stock <select id="ledger-stock">
      <option value="">All stocks</option>${config.stocks.map(stock => `<option value="${esc(stock)}" ${stock === symbol ? 'selected' : ''}>${esc(stock)}</option>`).join('')}
    </select></label></div>
    ${table(['Stock','Side','Entry time','Entry','Exit time','Exit','Shares','Stop','Charges','Net P&L','Exit reason'],ledger)}
    ${result.total>50 ? pagination(reportOffset,50,result.total,'ledger') : ''}
    <p class="disclosure">${result.config.strategy === 'open_volatile' ? 'Historical entries use the candle open. Fixed stops and targets use candle ranges, with stop priority if both are touched. Candle data cannot establish intrabar order or the pre-open basket. These variants split their independent total budget across four slots in both backtests and paper trading; paper exits use observed quotes.' : 'Entry fills follow saved settings. Next-open fills use the candle after completed confirmation; legacy modes use signal-candle prices.'}</p>`;
  reportNode.hidden = false;
  chart(reportNode.querySelector('canvas'),result.equity);
}

function table(columns, rows) {
  return rows.length ? `<div class="table-wrap"><table><thead><tr>${columns.map(col => `<th scope="col">${col}</th>`).join('')}
    </tr></thead><tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${cell}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` :
    '<p>No trades in this selection.</p>';
}

async function monitor(id, runPreset) {
  let run;
  try {
    while (true) {
      run = await api(`runs/${id}`);
      if (run.status !== 'running') break;
      message(`Testing ${presetName(runPreset, options.presets[runPreset])} Â· ${run.completed} / ${run.config.stocks.length} stocks`);
      await new Promise(resolve => setTimeout(resolve, 950));
    }
    if (run.status !== 'complete') throw new Error(run.error || 'Backtest failed.');
    message(`Backtest complete Â· ${fmt.format(run.summary.trades)} trades`);
    if (preset === runPreset && page === 'backtest') await showReport(id);
  } finally {
    activeRun = null;
    updateFields();
    if (preset === runPreset && page === 'backtest-history') await showHistory();
  }
}

root.addEventListener('submit', async event => {
  event.preventDefault();
  if (activeRun || !options.serverPresets.has(preset)) return;
  const config = readSettings();
  if (!config.stocks.length) return message('Select at least one stock.', true);
  // Retain valid defaults for controls that do not apply to this run.
  const seed = defaults();
  for (const name of Object.keys(config)) {
    if (root.elements.namedItem(name)?.disabled) config[name] = seed[name];
  }
  activeRun = true;
  updateFields();
  message('Starting local backtestâ€¦');
  try {
    const run = await api('runs', config);
    await monitor(run.id, config.preset);
  } catch (error) { message(error.message, true); }
  finally { activeRun = null; updateFields(); }
});

root.addEventListener('change', event => {
  if (event.target.name === 'rvolMode') {
    const volume = root.elements.namedItem('minRvol');
    if (event.target.value === 'opt_c1' && Number(volume.value) < 1000) volume.value = 500000;
    if (event.target.value === 'opt_a' && Number(volume.value) > 100) volume.value = 4;
  }
  updateFields();
});

root.addEventListener('click', event => {
  const command = event.target.dataset.command;
  if (command === 'reset') renderSettings(defaults());
  if (command === 'all' || command === 'none') {
    for (const field of root.querySelectorAll('[name="stock"]')) field.checked = command === 'all';
    updateFields();
  }
});

historyNode.addEventListener('click', async event => {
  const {report, restore, historyOffset: offset} = event.target.dataset;
  const version = viewVersion;
  try {
    if (report) await showReport(report);
    if (restore) {
      const run = await api(`runs/${restore}`);
      if (version === viewVersion) {
        configDrafts.set(preset, run.config);
        location.hash = `#${preset}/backtest`;
      }
    }
    if (offset !== undefined) { historyOffset = Number(offset); await showHistory(); }
  } catch (error) { if (version === viewVersion) message(error.message, true); }
});

reportNode.addEventListener('click', event => {
  const offset = event.target.dataset.ledgerOffset;
  if (offset !== undefined) showReport(reportId, Number(offset), reportSymbol).catch(error => message(error.message, true));
});
reportNode.addEventListener('change', event => {
  if (event.target.id === 'ledger-stock') showReport(reportId, 0, event.target.value).catch(error => message(error.message, true));
});

Promise.all([
  api('options'),
  fetch('/static/intraday2-presets.json', {cache: 'no-store'}).then(response => {
    if (!response.ok) throw new Error('Could not load the Intraday2 strategy presets.');
    return response.json();
  }),
]).then(async ([data, featured]) => {
  if (!Array.isArray(data.stocks) || !Array.isArray(data.paperStocks) || !data.coverage ||
      !data.presets || !Object.values(data.presets).every(preset => preset?.name && preset.settings)) {
    throw new Error('This Trader server is running an earlier Intraday2 API. Restart your local Trader server with start.ps1. Intraday2 also requires the production release.');
  }
  const serverPresets = new Set(Object.keys(data.presets));
  const baseSettings = Object.values(data.presets)[0]?.settings;
  const archivedPresets = Object.keys(data.archivedPresets || {});
  for (const key of archivedPresets) serverPresets.add(key);
  const presets = {...data.archivedPresets, ...data.presets};
  for (const [key, info] of Object.entries(featured)) {
    if (!serverPresets.has(key)) {
      presets[key] = {...info, settings: {...baseSettings, ...info.settings}};
    }
  }
  options = {...data, presets, serverPresets, featuredPresets: Object.keys(featured), archivedPresets};
  document.querySelector('#coverage').textContent = `${data.stocks.length} stocks Â· ${data.fromDate} to ${data.toDate}`;
  window.addEventListener('hashchange', showPreset);
  await showPreset();
  if (data.active && options.featuredPresets.includes(data.active.config.preset)) {
    activeRun = true;
    updateFields();
    await monitor(data.active.id, data.active.config.preset);
  }
}).catch(error => {
  message(error.message, true);
  if (error.signIn) {
    const link = document.createElement('a');
    link.href = '/';
    link.textContent = ' Open Trader workspace';
    statusNode.append(link);
  }
});
