import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from core.portfolio import intraday2_paper as paper, open_volatile_paper as volatile


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.clock=datetime.fromisoformat('2026-12-10T09:00:00+05:30')
        self.items={'INFY':dict(symbol='INFY',isin='TEST',key='TEST')}
        self.saved=dict(enabled=True,items=self.items,config=dict(stocks=['INFY']))

    @patch.object(paper.accounts,'enabled',return_value=False)
    @patch.object(paper,'saved_presets',return_value=[])
    @patch.object(paper.store,'token',return_value='unused')
    @patch.object(paper.store,'write')
    @patch.object(paper.store,'read')
    @patch.object(paper,'warmup',return_value=[{}])
    @patch.object(volatile,'quotes',return_value={'INFY':{}})
    def test_prepares_once_per_poll_without_orders_or_session(self,quotes,warmup,read,write,*_):
        read.side_effect=lambda name,default=None:self.saved if name==paper.key('a') else default
        paper.preflight(['a'],self.clock,None)
        quotes.assert_called_once()
        warmup.assert_called_once_with('TEST','INFY','2026-12-10')
        name,record=write.call_args.args
        self.assertEqual(name,'live/intraday2/preflight/2026-12-10')
        self.assertEqual(record['status'],'prepared')
        self.assertEqual(record['historyStocks'],1)
        self.assertEqual(record['quoteStocks'],1)
        self.assertNotIn('positions',record)

    @patch.object(paper.accounts,'enabled')
    def test_outside_preparation_window_does_no_work(self,users):
        for clock in (self.clock-timedelta(seconds=1),self.clock.replace(minute=14),self.clock+timedelta(days=2)):
            paper.preflight(['a'],clock,None)
        users.assert_not_called()

    @patch.object(paper.accounts,'enabled',return_value=False)
    @patch.object(paper,'saved_presets',return_value=[])
    @patch.object(paper.store,'token',side_effect=ValueError('Token unavailable'))
    @patch.object(paper.store,'write')
    @patch.object(paper.store,'read')
    @patch.object(paper.logger,'exception')
    def test_failure_is_recorded_for_retry_without_enabling_anything(self,log,read,write,*_):
        read.side_effect=lambda name,default=None:self.saved if name==paper.key('a') else default
        paper.preflight(['a'],self.clock,None)
        self.assertEqual(write.call_args.args[1]['status'],'failed')
        self.assertNotIn('/paper/',write.call_args.args[0])


if __name__=='__main__':unittest.main()
