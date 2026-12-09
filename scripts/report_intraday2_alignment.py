"""Render engine parity and original-ledger matching as distinct result tables."""
import argparse
import html
import json
from pathlib import Path


def table(headers, rows):
    esc=lambda v:html.escape(str(v))
    return '<table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join('<td>'+esc(v)+'</td>' for v in r)+'</tr>' for r in rows)+'</tbody></table>'


def render(reports):
    parts=['<!doctype html><html><head><meta charset="utf-8"><title>Friend-compatible replay results</title>',
        '<style>body{max-width:1150px;margin:36px auto;padding:0 24px;font:15px/1.55 system-ui;color:#17212e}h2{margin-top:32px}table{width:100%;border-collapse:collapse;font-size:13px;margin:14px 0}td,th{border:1px solid #d6dce4;padding:8px;vertical-align:top;text-align:left}th{background:#edf3f8}code{overflow-wrap:anywhere}li{margin:8px 0}.notice{padding:15px;background:#fff3dc}</style></head><body>',
        '<h1>Friend-compatible FIFO and gap ORB on our candles</h1>',
        '<p class="notice"><b>The original ledgers do not match completely.</b> Code parity on common inputs and reproduction of the original ledgers are different tests. This report keeps them separate.</p>',
        '<p>Local profiles use session indicator initialization, five FIFO slots, universe-order tie handling and the reference bot\'s per-stock gap budget. All price inputs come from our frozen candle data. No original prices, winner order, or timestamps were substituted to make a match.</p>',
        '<p>Confirmed-close/next-open entries and source-default target 0.7% are declared assumptions. Equivalent notional budgets are reconstructed from share counts (FIFO 500,000 split five ways; gap ORB 100,000 per stock). Neither is claimed as a recovered runtime manifest. Exits are not reconstructed: many were manual and tick paths are unavailable.</p>']
    for label, data in reports:
        parts.append('<h2>'+html.escape(label)+'</h2>')
        rows=[]
        for run in data['runs']:
            h=run['historicalComparison']
            rows.append([run['day'],'FIFO' if run['preset']=='orb-fifo' else 'Gap ORB',
                'PASS' if run['passed'] else 'FAIL',f"{h['stockDirectionMatches']} / {h['friendEntries']}",
                f"{h['exactEntryMatches']} / {h['friendEntries']}",
                ', '.join(x['symbol']+' '+x['side'] for x in h['missingFromReplay']) or 'None',
                ', '.join(x['symbol']+' '+x['side'] for x in h['extraInReplay']) or 'None'])
        parts.append(table(['Day','Strategy','Both engines on our data','Original stocks/directions','Exact original entries','Original stocks missing','Additional replay stocks'],rows))
        for run in data['runs']:
            parts.append('<h3>'+html.escape(run['day']+' '+run['preset'])+'</h3>')
            parts.append(table(['Stock','Direction','Replay entry','Price','Qty','Stop','Target'],[[t['symbol'],t['side'],t['entryTime'],t['entryPrice'],t['qty'],round(t['slPrice'],4),round(t['target'],4)] for t in run['productionEntries']]))
            parts.append(table(['Common stock','Replay time','Original time','Replay price','Original price','Replay qty','Original qty','Exact'],[[t['symbol'],t['replayTime'],t['friendTime'],t['replayPrice'],t['friendPrice'],t['replayQuantity'],t['friendQuantity'],t['exactEntryMatch']] for t in run['historicalComparison']['matchedDetails']]))
            if run.get('fallbackStocksWithoutOurCandles'):
                parts.append('<p>Fallback symbols without our supplied candles: '+html.escape(', '.join(run['fallbackStocksWithoutOurCandles']))+'. This is an intersection scenario, not proof of the actual complete live universe.</p>')
            window=run.get('observedWindowComparison')
            if window:
                h=window['result']
                parts.append('<p>Through last recorded friend exit '+html.escape(window['end'])+': '+str(h['stockDirectionMatches'])+'/'+str(h['friendEntries'])+' stock/direction overlap; '+str(h['exactEntryMatches'])+' exact entries; '+str(len(h['extraInReplay']))+' extra stocks. This is a coverage comparison, not evidence that the bot was stopped then.</p>')
            parts.append('<p>Input SHA-256: <code>'+run['inputSHA256']+'</code></p>')
            for source in run.get('originalLedgerSources',[]):
                parts.append('<p>Original ledger: '+html.escape(source)+'</p>')
    parts.extend(['<h2>What remains unresolved</h2><ul>',
        '<li>Our HCLTECH December 8 opening high is 1516; the friend FIFO report uses 1499. A close near 1502 passes his range and fails ours. Session initialization cannot repair an opening-range price disagreement.</li>',
        '<li>Friday HDFCBANK enters at 10:45 in the replay versus 10:15 in the original. Our full opening range is not broken at the earlier confirmed close.</li>',
        '<li>Source basket order, actual confirmation toggle, scan quote/instant, target and stop/pause time are not present in the supplied records. The generated scripts and state manifests are unavailable.</li>',
        '<li>Friend 09:44 entries cannot be represented as strict 09:45 next-open entries without changing timestamps or introducing unobserved tick data. Exact matches remain failures.</li>',
        '<li>All modifications are local. No production schedule, historical session, friend bot or broker account was changed.</li></ul></body></html>'])
    return '\n'.join(parts)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report',type=Path,action='append',required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    reports=[(path.stem,json.loads(path.read_text(encoding='utf-8'))) for path in a.report]
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(render(reports),encoding='utf-8')


if __name__=='__main__':main()
