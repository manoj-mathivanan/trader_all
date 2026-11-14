"""Pre-entry measurements. None of these functions reads entry-minute OHLC."""
import statistics


def vwap_path(bars):
    value,volume,values=0.,0.,[]
    for b in bars:
        value+=(b['high']+b['low']+b['close'])/3*b['volume']
        volume+=b['volume']
        values.append(value/volume if volume else None)
    return values


def proxy_alignment(bars,entry_time):
    prior=[b for b in bars if '09:15'<=b['time']<entry_time]
    h,m=map(int,entry_time.split(':'))
    required=h*60+m-(9*60+15)
    if len(prior)!=required or len({b['time'] for b in prior})!=required or required<6:
        return None
    values=vwap_path(prior)
    if values[-1] is None or values[-6] is None:
        return None
    return prior[-1]['close']>values[-1] and values[-1]>values[-6]


def features(bars,event,history,proxy_bars):
    i=event['index']
    prior=bars[:i]
    values=vwap_path(prior)
    # Latest completed, session-aligned 5-minute block. Not a forming bar.
    end=i//5*5
    start=end-5
    samples=[]
    for past in history[-20:]:
        if len(past)>end and past[0]['time']=='09:15':
            samples.append(sum(b['volume'] for b in past[start:end]))
    relative=None
    if start>=0 and len(samples)==20 and statistics.mean(samples)>0:
        relative=sum(b['volume'] for b in prior[start:end])/statistics.mean(samples)
    alignments={name:proxy_alignment(ps,bars[i]['time']) if ps is not None else None
                for name,ps in proxy_bars.items()}
    return dict(entry_time=bars[i]['time'],raw_entry=event['raw_entry'],
                distance_vwap_pct=(event['raw_entry']/values[-1]-1)*100 if values and values[-1] else None,
                mother_width_pct=(event['mother_high']-event['mother_low'])/event['raw_entry']*100,
                relative_volume_5m=relative,volume_history_sessions=len(samples),
                volume_block_start=bars[start]['time'] if start>=0 else None,
                volume_block_end=bars[end-1]['time'] if end else None,
                market_alignment=alignments)


def permits(feature,name):
    if name=='baseline':
        return True
    if name=='market-sector':
        a=feature['market_alignment']
        return a.get('NIFTYBEES') is True and a.get('BANKBEES') is True
    if name.startswith('stretch-'):
        return feature['distance_vwap_pct'] is not None and feature['distance_vwap_pct']<=float(name.split('-')[1])
    if name.startswith('width-'):
        return feature['mother_width_pct']<=float(name.split('-')[1])
    if name=='volume-1.5':
        return feature['relative_volume_5m'] is not None and feature['relative_volume_5m']>=1.5
    raise ValueError('Unknown entry filter.')
