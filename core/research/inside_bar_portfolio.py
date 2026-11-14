"""Minute-close scanning with one fully allocated, sequential long position."""
from array import array
from collections import Counter,deque
import math
from core.research.inside_bar import inside,summary,trade


def minute(index):
    n=9*60+15+index
    return f'{n//60:02d}:{n%60:02d}'


class Bars:
    """Compact columns preserve OHLC without retaining millions of dictionaries."""
    def __init__(self,day,columns):
        self.day,self.columns=day,columns

    def __len__(self):
        return len(self.columns['open'])

    def __getitem__(self,i):
        if isinstance(i,slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        if i<0:i+=len(self)
        if i>=len(self):raise IndexError(i)
        return dict(date=self.day,time=minute(i),**{k:self.columns[k][i] for k in ('open','high','low','close','volume')})


def prepare(day,bars,history):
    """History is prior regular sessions only, never the current day's volume."""
    if len(bars)!=375 or bars[0]['time']!='09:15' or bars[-1]['time']!='15:29':
        raise ValueError('Portfolio scanner requires a complete regular session.')
    columns={k:array('d',(b[k] for b in bars)) for k in ('open','high','low','close','volume')}
    vwap=array('d')
    total,value=0.,0.
    for b in bars:
        total+=b['volume']
        value+=(b['high']+b['low']+b['close'])/3*b['volume']
        vwap.append(value/total if total else math.nan)
    block_volumes=[sum(columns['volume'][i:i+5]) for i in range(0,375,5)]
    relative=array('d')
    for block,current in enumerate(block_volumes):
        denominator=sum(past[block] for past in history)/20 if len(history)==20 else 0
        relative.append(current/denominator if denominator>0 else math.nan)
    # Append only after the current session's features have been calculated.
    history.append(block_volumes)
    return dict(bars=Bars(day,columns),vwap=vwap,relative_volume=relative)


def simulate(prepared,expected,priority,*,capital=500000,leverage=5,execution_bps=2,
             relative_volume_min=None,entry_mode='next_open'):
    if not priority or len(set(priority))!=len(priority) or capital<=0 or not 0<leverage<=5 or entry_mode not in ('next_open','boundary'):
        raise ValueError('Invalid portfolio configuration.')
    initial=capital
    trades,curve,skipped=[],[],[]
    counters=Counter()
    for day in expected:
        datasets=prepared.get(day,{})
        if not all(symbol in datasets for symbol in priority):
            skipped.append(dict(date=day,reason='Special or incomplete session for one or more universe members'))
            curve.append(dict(date=day,equity=capital))
            continue
        if capital<=0:
            skipped.append(dict(date=day,reason='Capital exhausted'))
            curve.append(dict(date=day,equity=capital))
            continue
        armed={}
        j=1
        day_start=len(trades)
        while j<359 and capital>0:
            # j is a completed candle, entered no earlier than j+1 open.
            candidates=[]
            for symbol in priority:
                data=datasets[symbol]
                bars=data['bars']
                b=bars[j]
                setup=armed.get(symbol)
                if setup:
                    mother,signal_index=setup
                    direction=None
                    if b['open']>mother['high']:direction='long'
                    elif b['open']<mother['low']:direction='short'
                    else:
                        up,down=b['high']>mother['high'],b['low']<mother['low']
                        if up and down:
                            direction='ambiguous'
                        elif up:direction='long'
                        elif down:direction='short'
                    if direction:
                        armed.pop(symbol,None)
                        counters['breakouts_'+direction]+=1
                    if direction=='long':
                        vw=data['vwap']
                        known=j if entry_mode=='next_open' else j-1
                        block=(known+1)//5-1
                        rv=data['relative_volume'][block] if block>=0 else math.nan
                        boundary=max(b['open'],mother['high'])
                        reference=b['close'] if entry_mode=='next_open' else boundary
                        qualifies=known>=5 and reference>vw[known] and vw[known]>vw[known-5]
                        if not qualifies:counters['rejected_vwap']+=1
                        elif relative_volume_min is not None and not rv>=relative_volume_min:
                            counters['rejected_relative_volume']+=1
                        else:
                            counters['qualifying_candidates']+=1
                            candidates.append((symbol,dict(index=j+1 if entry_mode=='next_open' else j,
                                direction='long',raw_entry=bars[j+1]['open'] if entry_mode=='next_open' else boundary,
                                signal_time=minute(signal_index),confirmation_time=minute(j) if entry_mode=='next_open' else None,
                                mother_high=mother['high'],mother_low=mother['low'],
                                decision_close=b['close'] if entry_mode=='next_open' else None,
                                decision_vwap=vw[known],relative_volume=rv)))
                if inside(bars[j-1],b):
                    armed[symbol]=(bars[j-1],j)
            if not candidates:
                j+=1
                continue
            if len(candidates)>1:
                counters['simultaneous_candidate_minutes']+=1
                counters['lower_priority_candidates_skipped']+=len(candidates)-1
            # Priority was fixed before seeing prices, returns or target outcomes.
            entered=False
            for symbol,event in candidates:
                result=trade(datasets[symbol]['bars'],event,capital,leverage,execution_bps,
                             target_pct=.2,holding_minutes=180)
                if result is None:
                    counters['insufficient_capital_candidates']+=1
                    continue
                result.update(symbol=symbol,decision_close=event['decision_close'],
                              decision_vwap=event['decision_vwap'],
                              relative_volume=event['relative_volume'] if math.isfinite(event['relative_volume']) else None,
                              entry_mode='completed_minute_scan_next_open' if entry_mode=='next_open' else 'idealized_boundary_fill',
                              priority_rank=priority.index(symbol)+1)
                trades.append(result)
                capital=result['closing_capital']
                h,m=map(int,result['exit_time'].split(':'))
                # Resume at exit-minute close. Stale setups from occupied time
                # are discarded; fresh inside-bar pairs may arm from this close.
                j=h*60+m-(9*60+15)
                armed={}
                entered=True
                break
            if not entered:j+=1
        if len(trades)==day_start:
            skipped.append(dict(date=day,reason='No affordable qualifying signal while flat'))
        curve.append(dict(date=day,equity=capital))
    peak,drawdown=initial,0.
    for point in curve:
        peak=max(peak,point['equity'])
        drawdown=max(drawdown,(peak-point['equity'])/peak*100)
    previous=None
    for t in trades:
        if previous:
            assert (t['date'],t['entry_time'])>(previous['date'],previous['exit_time'])
            assert math.isclose(t['opening_capital'],previous['closing_capital'],abs_tol=1e-7)
        if t['confirmation_time']:assert t['entry_time']>t['confirmation_time']
        assert t['quantity']==int(t['opening_capital']*leverage/t['entry_price'])
        previous=t
    return dict(strategy='Top-ten Nifty 50 sequential one-position inside-bar + rising VWAP',
                start=expected[0],end=expected[-1],starting_capital=initial,final_capital=capital,
                return_pct=(capital/initial-1)*100,max_session_close_drawdown_pct=drawdown,
                config=dict(target_pct=.2,max_holding_minutes=180,day_cutoff='15:15',
                            leverage=leverage,execution_bps_per_side=execution_bps,
                            relative_volume_min=relative_volume_min,max_parallel_positions=1,
                            allocation='Whole shares floor(all current account capital × leverage / executed entry)',
                            stock_priority=priority,entry_mode=entry_mode,stop_loss=None),
                summary=summary(trades),by_stock={s:summary([t for t in trades if t['symbol']==s]) for s in priority},
                counters=dict(counters),trades=trades,curve=curve,skipped=skipped,
                expected_sessions=len(expected),traded_sessions=len({t['date'] for t in trades}),
                assumptions=[
                    'One account, one long position at a time. All current capital backs the position at specified leverage; net results compound after EVERY completed trade. No daily trade-count limit.',
                    'Only scan while flat. A completed inside candle arms its mother range. The first subsequent directional break consumes the setup; shorts and ambiguous both-boundary breaks are rejected. New completed inside bars replace pending setups.',
                    'Detect breakouts using completed one-minute OHLC; require that candle close above session VWAP and VWAP above its value five minutes earlier. Enter NEXT minute open with adverse execution allowance. This differs from earlier immediate boundary-fill experiments.',
                    'Boundary sensitivity instead uses only VWAP/volume through the preceding minute and fills at the mother high or gap open in the breakout minute. This is idealized; when several stocks break out in one minute, fixed rank cannot establish which really triggered first.',
                    'Relative volume, when enabled, uses latest fully completed session-aligned five-minute block divided by mean same-clock block of prior 20 regular sessions, threshold 1.5. No current-session data in historical denominator.',
                    'Simultaneous eligible signals resolved by frozen index-weight rank, never subsequent performance. No ranking by within-minute timing, which OHLC cannot identify.',
                    'No signal queues or setups retained from occupied periods. Resume scanning at exit-minute close; earliest next entry is a later minute open. Fresh setups required after exits.',
                    'Target 0.2% from executed entry; otherwise exit at entry + 180 minutes open or 15:15 open, whichever is earlier. No protective price stop. Target touches assume fills.',
                    'Trade-date Zerodha fees and specified adverse spread/slippage allowance per side, including exits. No tick-size, depth/queue, market-impact, margin-call, liquidation or intraday margin-availability model. Fees debited at exit; no separate fee reserve.',
                    'Frozen October 2026 top-ten universe tested backward; not point-in-time historical weights or membership. Rankings selected using future information relative to early history; results are exploratory.',
                    'Session-close drawdown understates possible intraday account losses. Not an unseen-data validation or live profitability claim.'
                ])
