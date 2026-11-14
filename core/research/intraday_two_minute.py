"""Causal two-minute HDFCBANK RSI/EMA/SAR/VWAP breakout experiment."""
from datetime import datetime, timedelta
import hashlib
import json
import math

from core.research import intraday_data
from core.research.intraday_indicators import ISIN, indicator_series, fees_for, position_size
from core.execution.zerodha import SOURCES

REPORT_ID = 'hdfcbank-rsi-ema-sar-vwap-2m'
CONFIG = dict(interval_minutes=2, entry_after='09:45', exit_time='15:15', stop_active_from='15:00',
    rsi_period=14, long_rsi_above=45, short_rsi_below=45, ema_period=20,
    sar_start=.02, sar_increment=.02, sar_max=.20, wick_filter_enabled=False, max_wick_ratio=.30,
    target_pct=.3, leverage=5, skip_candles_after_entry=1)


def two_minutes(bars):
    """Anchor pairs to the session open; exclude its last unpaired minute."""
    result = []
    for i in range(0, len(bars)-1, 2):
        a, b = bars[i:i+2]
        start = datetime.fromisoformat(a['date']+'T'+a['time'])
        second = datetime.fromisoformat(b['date']+'T'+b['time'])
        if second-start != timedelta(minutes=1):
            raise ValueError('Cannot aggregate nonconsecutive minute candles.')
        result.append(dict(date=a['date'], time=a['time'],
            close_time=(start+timedelta(minutes=2)).strftime('%H:%M'),
            open=a['open'], high=max(a['high'],b['high']), low=min(a['low'],b['low']),
            close=b['close'], volume=a['volume']+b['volume']))
    return result


def indicators(bars):
    """Continuous EMA/Wilder RSI/SAR, and per-session typical-price VWAP."""
    values = indicator_series(bars)
    ema, day, weighted, volume = None, None, 0., 0.
    for i, (b, v) in enumerate(zip(bars, values)):
        if i == 19:
            ema = sum(x['close'] for x in bars[:20])/20
        elif i > 19:
            ema += 2/21*(b['close']-ema)
        if day != b['date']:
            day, weighted, volume = b['date'], 0., 0.
        weighted += (b['high']+b['low']+b['close'])/3*b['volume']
        volume += b['volume']
        v.pop('ma')
        v.update(ema=ema, vwap=weighted/volume if volume else None)
    return values


def wick_ratio(b):
    span = b['high']-b['low']
    return max(0., (span-abs(b['close']-b['open']))/span) if span > 0 else None


def signal(b, v):
    wick = wick_ratio(b)
    if CONFIG['wick_filter_enabled'] and (wick is None or wick > CONFIG['max_wick_ratio']+1e-12):
        return None
    if any(v[k] is None for k in ('rsi','ema','sar','vwap')):
        return None
    if b['close'] > b['open'] and b['close'] > max(v['ema'],v['sar'],v['vwap']) and v['rsi'] > CONFIG['long_rsi_above']:
        return 'long'
    if b['close'] < b['open'] and b['close'] < min(v['ema'],v['sar'],v['vwap']) and v['rsi'] < CONFIG['short_rsi_below']:
        return 'short'
    return None


def breakout_fill(bars, signal_index, direction):
    """First setup's order lives until filled or 15:15; no retrospective fills."""
    short = direction == 'short'
    trigger = bars[signal_index]['low' if short else 'high']
    for j in range(signal_index+1,len(bars)):
        b = bars[j]
        if b['time'] >= '15:15':
            return None
        if (b['low'] <= trigger if short else b['high'] >= trigger):
            price = min(trigger,b['open']) if short else max(trigger,b['open'])
            return price,j,price!=trigger
    return None


def trade_exit(bars, entry_index, target, stop, direction, *, minute_bars=None):
    """Target after skip; activate stop at the configured time using boundary minutes."""
    short = direction == 'short'
    activation = CONFIG['stop_active_from']
    for j in range(entry_index+1,len(bars)):
        b = bars[j]
        if b['time'] == '15:15':
            return b['open'],j,'Session exit',False,b['time']
        if j == entry_index+1:
            continue
        end=(datetime.strptime(b['time'],'%H:%M')+timedelta(minutes=2)).strftime('%H:%M')
        if b['time'] < activation < end:
            # The 14:59–15:01 bar cannot activate a stop on its pre-15:00 low/high.
            candles=[m for m in (minute_bars or []) if b['time']<=m['time']<end]
            if len(candles)!=2 or [m['time'] for m in candles]!=[b['time'],activation]:
                raise ValueError(f'Need source minute candles across the {activation} stop activation.')
        else:
            candles=[b]
        for current in candles:
            active=current['time']>=activation
            gap = active and (current['open'] >= stop if short else current['open'] <= stop)
            if gap:
                return current['open'],j,'Stop loss (gap)',False,current['time']
            target_hit = current['low'] <= target <= current['high']
            stop_hit = active and current['low'] <= stop <= current['high']
            if stop_hit:
                return stop,j,'Stop loss',target_hit,current['time']
            if target_hit or (current['open'] <= target if short else current['open'] >= target):
                return target,j,'Target reached',False,current['time']
    raise ValueError('Missing 15:15 session exit.')


def simulate(sessions, expected, warmup_day, *, capital=100000):
    from scripts.backfill_nifty50_stock_minutes import stock_audit
    if not expected or expected != sorted(set(expected)) or warmup_day >= expected[0]:
        raise ValueError('Need ordered unique sessions and a previous warmup day.')
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError('Starting equity must be positive.')
    ordered, by_day, digest = [], {}, hashlib.sha256()
    for day in [warmup_day,*expected]:
        record = sessions.get(day)
        if not record or record.get('instrument',{}).get('isin') != ISIN:
            raise ValueError(f'Missing or wrong instrument: {day}')
        minutes = intraday_data.cached_bars(record,day,1)
        audit = stock_audit(day,minutes,ISIN)
        if any(audit[k] for k in ('missing_minutes','extra_minutes','duplicate_minutes')):
            raise ValueError(f'Incomplete session: {day}')
        digest.update(json.dumps([day,minutes],sort_keys=True,separators=(',', ':')).encode())
        bars = two_minutes(minutes)
        by_day[day] = len(ordered),bars,minutes
        ordered.extend(bars)
    values = indicators(ordered)
    initial, days, skipped = capital, [], []
    curve = [dict(date=expected[0]+' · initial',equity=capital)]
    for day in expected:
        offset,bars,minutes = by_day[day]
        reason, trade = 'No qualifying signal',None
        if not bars or bars[0]['time']!='09:15' or not any(b['time']=='15:15' for b in bars):
            reason='Special session without regular entry/exit times'
        else:
            for i,b in enumerate(bars):
                if b['close_time'] >= '15:15':
                    break
                if b['close_time'] <= CONFIG['entry_after']:
                    continue
                direction = signal(b,values[offset+i])
                if not direction:
                    continue
                fill = breakout_fill(bars,i,direction)
                if fill is None:
                    reason='First qualifying breakout order not filled before 15:15'
                    break
                entry,j,entry_gap = fill
                target=entry*(.997 if direction=='short' else 1.003)
                stop=b['high'] if direction=='short' else b['low']
                quantity=position_size(capital,entry,stop,target,direction,day)
                if not quantity:
                    reason='Insufficient equity including charges'
                    break
                price,k,exit_reason,ambiguous,exit_time=trade_exit(bars,j,target,stop,direction,minute_bars=minutes)
                fees=fees_for(entry,price,quantity,direction,day)
                charges=sum(fees.values())
                gross=(entry-price if direction=='short' else price-entry)*quantity
                # Mandatory exit can precede an otherwise skipped/monitored bar.
                skipped_time=bars[j+1]['time'] if bars[j+1]['time']<'15:15' else None
                monitor=bars[min(j+2,len(bars)-1)]['time']
                monitor=min(monitor,'15:15')
                trade=dict(date=day,direction=direction,signal_time=b['time'],
                    signal_close_time=b['close_time'],entry_time=bars[j]['time'],
                    entry_time_basis='two-minute fill candle start; exact intrabar time unknown',
                    entry_price=entry,entry_trigger=b['low' if direction=='short' else 'high'],
                    entry_gap=entry_gap,signal_open=b['open'],signal_high=b['high'],
                    signal_low=b['low'],signal_close=b['close'],wick_ratio=wick_ratio(b),
                    **values[offset+i],quantity=quantity,target_price=target,stop_price=stop,
                    skipped_candle_time=skipped_time,monitoring_from=monitor,
                    stop_active_from=CONFIG['stop_active_from'],
                    stop_monitoring_from=max(monitor,CONFIG['stop_active_from']),
                    exit_candle_time=bars[k]['time'],exit_time=exit_time,exit_price=price,exit_reason=exit_reason,
                    entry_side='sell' if direction=='short' else 'buy',
                    exit_side='buy' if direction=='short' else 'sell',ambiguous_exit=ambiguous,
                    outcome='success' if exit_reason=='Target reached' else 'failure',
                    fees=fees,charges=charges,brokerage=fees['brokerage'],
                    other_charges=charges-fees['brokerage'],gross_pnl=gross,net_pnl=gross-charges,
                    opening_capital=capital,closing_capital=capital+gross-charges)
                capital=trade['closing_capital']
                days.append(trade)
                break
        if trade is None:
            skipped.append(dict(date=day,reason=reason))
        curve.append(dict(date=day,equity=capital))
    peak,drawdown=initial,0
    for p in curve:
        peak=max(peak,p['equity'])
        drawdown=max(drawdown,(peak-p['equity'])/peak*100)
    gross=sum(t['gross_pnl'] for t in days)
    charges=sum(t['charges'] for t in days)
    wins=sum(t['net_pnl'] for t in days if t['net_pnl']>0)
    losses=-sum(t['net_pnl'] for t in days if t['net_pnl']<0)
    return dict(id=REPORT_ID,strategy_type='rsi_ema_sar_vwap_2m',stock='HDFCBANK',isin=ISIN,
        stock_name='HDFC Bank Ltd.',direction='both',config=CONFIG.copy(),interval_minutes=2,
        strategy='2m RSI / EMA / SAR / VWAP · after 09:45 · long RSI>45 / short RSI<45 · stop from 15:00 · wick filter off',
        start=expected[0],end=expected[-1],warmup_day=warmup_day,starting_capital=initial,
        starting_buying_power=initial*5,capital_basis='equity; requested ₹5 lakh includes 5x leverage',
        leverage=5,entry_after=CONFIG['entry_after'],target_pct=.3,stop_loss_enabled=True,
        stop_active_from=CONFIG['stop_active_from'],outcome_basis='target_reached',
        trade_count=len(days),trading_days=len(days),expected_sessions=len(expected),
        success_days=sum(t['outcome']=='success' for t in days),
        failure_days=sum(t['outcome']=='failure' for t in days),
        net_profitable_days=sum(t['net_pnl']>0 for t in days),
        stop_loss_exits=sum(t['exit_reason'].startswith('Stop loss') for t in days),
        ambiguous_days=sum(t['ambiguous_exit'] for t in days),
        total_gross_pnl=gross,total_charges=charges,total_brokerage=sum(t['brokerage'] for t in days),
        final_pnl=gross-charges,final_capital=capital,return_pct=(capital/initial-1)*100,
        max_drawdown_pct=drawdown,profit_factor=wins/losses if losses else None,
        expectancy_rupees=(gross-charges)/len(days) if days else 0,
        days=days,skipped=skipped,curve=curve,input_sha256=digest.hexdigest(),fee_sources=SOURCES,
        assumptions=[
            '₹5 lakh INCLUDING 5x leverage means ₹1 lakh starting equity and ₹5 lakh initial gross buying power. Net equity compounds; whole-share sizing reserves both legs estimated charges.',
            'Two-minute candles anchored at 09:15 (09:15–09:17, 09:17–09:19, ...). The unpaired final minute at 15:29 is excluded, never treated as a full 2m candle.',
            'Indicators start on the full previous trading day and continue before 09:45, while orders wait, on ignored candles and after exits. EMA/RSI/SAR carry across sessions without a daily reset.',
            'Wilder RSI14 (flat=50); EMA20 seeded by the first 20 closes then alpha=2/21; SAR .02/.02/.20. Each uses only completed 2m candles.',
            'VWAP resets each session: cumulative 2m (high+low+close)/3 × volume divided by cumulative volume. This is a candle-based VWAP approximation; zero cumulative volume cannot qualify.',
            'Wick filter disabled: combined wick ratio is retained in the ledger for inspection but never gates entries. Candle must still be green for long or red for short; doji do not qualify.',
            'Long: green, close strictly above EMA, SAR and VWAP, RSI>45. Short: red, close strictly below all three, RSI<45. Only close is compared, not every OHLC value.',
            'No early signals are queued. Eligible signal must close strictly after 09:45. With 09:15-anchored 2m bars, earliest signal starts 09:45, closes 09:47; first possible fill is the subsequent candle beginning 09:47.',
            'The first eligible setup places a breakout order at signal high (buy) or signal low (sell), valid until filled or 15:15. No additional setups are selected while that order waits; an unfilled order is not a trade.',
            'Entry only occurs on a subsequent 2m candle reaching the trigger. Gaps through the trigger fill at the worse opening price. Intrabar entry timestamps identify the fill candle start, not an exact tick.',
            'Targets are 0.3% from ACTUAL entry for both directions. Stop stays at signal low for long, signal high for short. Short exits always BUY to cover.',
            'Do not assess exits on the entry candle because intrabar sequence is unknown; ignore the next complete 2m candle after entry too. Monitor from the following candle. Skipped movements do not trigger exits retroactively.',
            'Stops are disabled before 15:00 IST; the 0.3% target remains active after the existing candle skip. Keep the original signal-candle stop, activating at 15:00 or after the skip if later. Earlier stop breaches do not trigger retrospective exits.',
            'Use source 1m candles only to split 14:59–15:01 at the exact 15:00 activation. A pre-15:00 target can close first; otherwise a price already beyond the stop at 15:00 exits at the 15:00 open. Other signal/exit checks use 2m bars.',
            'Once stops are active, if both stop and target are inside a monitored candle, take stop first and flag it. Adverse stop gaps fill at open; favorable target gaps fill at target without price improvement.',
            'Force close at the 15:15 opening price, overriding any skip; no entries at/after 15:15. Never inspect the cutoff candle high/low. At most one filled trade per day, no overnight positions.',
            'Zerodha historical trade-date intraday fees include brokerage on both orders, STT, exchange, IPFT, SEBI, stamp and GST. Excludes contract-note rounding, auto-square-off fees, AMC and income tax.',
            'Zero additional slippage/spread, tick rounding, market impact, margin availability or forced liquidation model. Success means target reached; drawdown uses daily closing equity.',
            'Capital interpretation, order lifetime and execution details remain the previously stated working assumptions.'
        ])
