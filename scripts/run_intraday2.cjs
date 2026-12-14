'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {resampleBars, enrichBarsWithIndicators, buildAllowedSymbolsByDate,
  executeSingleSymbolBacktest, selectPaperCandidates, scoreTrades, summarize, computeZerodhaIntradayCharges} = require('../core/research/intraday2_engine.cjs');

const minutes = time => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

function run(dataset, request, output) {
  const settings = JSON.parse(fs.readFileSync(request, 'utf8'));
  const config = {...settings, entryStartMins: minutes(settings.entryStart), entryEndMins: minutes(settings.entryEnd)};
  const inputs = [];
  const scanBars = Object.create(null);
  const needsScan = !config.indicatorsOnly && config.universeFilter.startsWith('top');

  function load(symbol, expectedHash) {
    if (!/^[A-Z0-9&-]+$/.test(symbol)) throw new Error('Invalid symbol');
    const bytes = fs.readFileSync(path.join(dataset, symbol + '.input.json'));
    const hash = sha256(bytes);
    if (expectedHash && hash !== expectedHash) throw new Error('Candle file changed during the run for ' + symbol);
    const bars = JSON.parse(bytes).filter(bar => bar.date <= config.toDate);
    for (const bar of bars) bar.mins = minutes(bar.time);
    if (!expectedHash) inputs.push({symbol, sha256: hash, candles: bars.length, firstDate: bars[0]?.date});
    if (config.paper) config.paperCutoff = bars.at(-1).mins + 1;
    return resampleBars(bars, config.timeframeMins);
  }

  if (needsScan) {
    for (const symbol of config.stocks) {
      const bars = load(symbol);
      // The scanner needs only candles through the last possible scan and the prior session's close.
      scanBars[symbol] = bars.filter((bar, index) => bar.mins <= config.entryEndMins ||
        bars[index + 1]?.date !== bar.date);
    }
  }
  const scanInput = config.paper
    ? Object.fromEntries(Object.entries(scanBars).map(([symbol, bars]) =>
      [symbol, bars.filter(bar => bar.date !== config.toDate || bar.mins + config.timeframeMins <= config.paperCutoff)]))
    : scanBars;
  const allowed = buildAllowedSymbolsByDate(scanInput, config);
  let candidates = [];
  const indicators = {};
  for (const [index, symbol] of config.stocks.entries()) {
    const bars = enrichBarsWithIndicators(load(symbol, needsScan ? inputs[index].sha256 : undefined), config);
    if (config.indicatorsOnly) indicators[symbol] = {stDir:bars.at(-1)?.stDir, stLine:bars.at(-1)?.stLine};
    else candidates = candidates.concat(executeSingleSymbolBacktest(symbol, bars, allowed, config));
    console.log(JSON.stringify({completed: index + 1}));
  }
  const positions = [];
  const trades = config.paper ? selectPaperCandidates(candidates, config).filter(trade => {
      if (trade.exitPrice === undefined) {
        positions.push(trade);
        return false;
      }
      trade.grossPnl = (trade.side === 'BUY' ? 1 : -1) * (trade.exitPrice - trade.entryPrice) * trade.qty;
      trade.charges = computeZerodhaIntradayCharges(trade.side, trade.qty, trade.entryPrice, trade.exitPrice);
      trade.netPnl = trade.grossPnl - trade.charges;
      return true;
    }).sort((a, b) => a.exitTime.localeCompare(b.exitTime)) : scoreTrades(candidates, config);
  const stocks = config.stocks.map(symbol => ({
    symbol, ...summarize(trades.filter(trade => trade.symbol === symbol), config.capital)
  }));
  const result = {config: settings, inputs, summary: summarize(trades, config.capital), stocks, trades, positions,
    engineSHA256: sha256(fs.readFileSync(require.resolve('../core/research/intraday2_engine.cjs')))};
  if (config.indicatorsOnly) result.indicators = indicators;
  if (config.strategy === 'open_volatile') {
    result.strategySHA256 = sha256(fs.readFileSync(require.resolve('../core/research/open_volatile.cjs')));
    result.executionModel = config.s5SlMode === 'fixed_pct'
      ? 'Candle-open entries; fixed percentage target and stop; stop-first OHLC approximation. Paper fills use observed quotes.'
      : 'Reference candle-open entries and candle-close reversal approximation; not tick-level paper execution.';
  }
  fs.writeFileSync(output + '.tmp', JSON.stringify(result));
  fs.renameSync(output + '.tmp', output);
}

try {
  run(...process.argv.slice(2));
} catch (error) {
  console.error(error);
  process.exitCode = 1;
}
