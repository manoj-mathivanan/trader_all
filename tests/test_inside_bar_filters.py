from copy import deepcopy
import unittest
from core.research.inside_bar_filters import features,permits,proxy_alignment,vwap_path
from core.research.inside_bar import simulate
from tests.test_intraday_target import session


class EntryFilterTests(unittest.TestCase):
    day='2024-11-04'

    def setUp(self):
        self.bars=session(self.day)['bars']
        self.event=dict(index=6,raw_entry=100.1,mother_high=100.1,mother_low=99.9)

    def test_zero_volume_index_has_no_vwap(self):
        bars=deepcopy(self.bars[:6])
        for b in bars:b['volume']=0
        self.assertTrue(all(v is None for v in vwap_path(bars)))
        self.assertIsNone(proxy_alignment(bars,'09:21'))

    def test_proxy_alignment_uses_complete_past_only(self):
        bars=deepcopy(self.bars)
        for i,b in enumerate(bars[:6]):
            for key in ('open','high','low','close'):b[key]=100+i*.1
        self.assertTrue(proxy_alignment(bars,'09:21'))
        bars[6].update(close=1,high=999,low=1,volume=1e12)
        self.assertTrue(proxy_alignment(bars,'09:21'))
        self.assertIsNone(proxy_alignment(bars[1:],'09:21'))
        self.assertIsNone(proxy_alignment(bars,'09:20'))

    def test_volume_uses_aligned_completed_block_and_twenty_prior_sessions(self):
        history=[deepcopy(self.bars) for _ in range(20)]
        for b in self.bars[:5]:b['volume']=2000
        self.bars[5]['volume']=1e9
        f=features(self.bars,self.event,history,{'NIFTYBEES':None,'BANKBEES':None})
        self.assertEqual(f['relative_volume_5m'],2)
        self.assertEqual(f['volume_block_start'],'09:15')
        self.assertEqual(f['volume_block_end'],'09:19')
        self.assertIsNone(features(self.bars,self.event,history[:19],{})['relative_volume_5m'])

    def test_no_entry_candle_leak_and_fixed_mother_width(self):
        history=[deepcopy(self.bars) for _ in range(20)]
        first=features(self.bars,self.event,history,{})
        self.bars[6].update(high=999,low=1,close=999,volume=1e12)
        self.assertEqual(first,features(self.bars,self.event,history,{}))
        self.assertAlmostEqual(first['mother_width_pct'],.2/100.1*100)
        self.assertAlmostEqual(first['distance_vwap_pct'],.1)

    def test_exact_thresholds_and_unknown_proxy_rejected(self):
        f=dict(market_alignment={'NIFTYBEES':True,'BANKBEES':True},
               distance_vwap_pct=.2,mother_width_pct=.2,relative_volume_5m=1.5)
        for name in ('market-sector','stretch-0.2','width-0.2','volume-1.5'):
            self.assertTrue(permits(f,name))
        self.assertFalse(permits({**f,'relative_volume_5m':None},'volume-1.5'))
        self.assertFalse(permits({**f,'market_alignment':{'NIFTYBEES':True,'BANKBEES':None}},'market-sector'))
        self.assertFalse(permits({**f,'distance_vwap_pct':.21},'stretch-0.2'))

    def test_date_mask_does_not_reenter_or_change_prices(self):
        data=session(self.day,{'09:15':[100,101,99,100],'09:16':[100,100.5,99.5,100],
                               '09:17':[100,101.4,100,101]})
        base=simulate({self.day:data},[self.day])
        allowed=simulate({self.day:data},[self.day],allowed_dates={self.day},entry_filter_name='test')
        rejected=simulate({self.day:data},[self.day],allowed_dates=set(),entry_filter_name='test')
        self.assertEqual(base['trades'],allowed['trades'])
        self.assertEqual(rejected['trades'],[])
        self.assertEqual(rejected['final_capital'],500000)


if __name__=='__main__':
    unittest.main()
