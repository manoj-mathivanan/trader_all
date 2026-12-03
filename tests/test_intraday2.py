import unittest
from datetime import datetime
from threading import Event
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from dashboard.api import intraday2
from dashboard.shared import create_app, PRODUCTION
from core.portfolio import intraday2_paper as paper
from core.research.intraday_data import IST


class Intraday2Tests(unittest.TestCase):
    @patch.object(paper.accounts, 'enabled', return_value=False)
    @patch.object(paper.store, 'read')
    @patch.object(paper.store, 'token', return_value='test')
    @patch.object(paper, 'tick')
    def test_scheduler_starts_at_0915_ist_on_weekdays(self, tick, _token, read, _accounts):
        preset = 'orb-8-2'
        schedule = {'enabled': True}
        read.side_effect = lambda name, default=None: schedule if name == paper.key(preset) else default
        for stamp in ('2026-11-30T09:14:59', '2026-11-29T09:15:00', '2026-11-30T15:36:00'):
            clock = datetime.fromisoformat(stamp).replace(tzinfo=IST)
            paper.statuses([preset], clock, {}, Event(), None)
        tick.assert_not_called()
        for stamp in ('2026-11-30T09:15:00', '2026-11-30T15:15:00'):
            clock = datetime.fromisoformat(stamp).replace(tzinfo=IST)
            paper.statuses([preset], clock, {}, Event(), None)
            tick.assert_called_with(preset, schedule, clock, 'test', {}, None)
        self.assertEqual(tick.call_count, 2)

    @patch.object(paper.store, 'write')
    @patch.object(paper.store, 'read')
    @patch.object(paper, 'provider_candles')
    def test_square_off_uses_the_1515_open_without_saving_an_unfinished_candle(self, fetch, read, write):
        day = '2026-11-30'
        clock = datetime.fromisoformat(day + 'T15:15:30').replace(tzinfo=IST)
        prior = [{'time': f'{minute // 60:02}:{minute % 60:02}'} for minute in range(555, 915)]
        read.return_value = prior
        fetch.return_value = [[day + 'T15:15:00+05:30', 100, 102, 98, 101, 500]]
        item = {'symbol': 'INFY', 'isin': 'INE009A01021'}
        bars = paper.fetch_current(item, clock, 'test', None)
        self.assertEqual(len(bars), 361)
        self.assertEqual(bars[-1]['open'], 100)
        self.assertEqual(bars[-1]['close'], 100)
        write.assert_not_called()
        completed = paper.fetch_current(item, clock.replace(minute=16), 'test', None)
        self.assertEqual(completed[-1]['close'], 101)
        write.assert_called_once_with(f'{paper.MARKET}/{item["isin"]}/{day}', completed)

    @patch.object(paper.store, 'read', return_value={'status': 'complete'})
    @patch.object(paper, 'fetch_current', return_value=[])
    @patch.object(paper.intraday2_runner, 'invoke')
    def test_completed_session_archives_candles_at_market_close_without_replaying_orders(self, invoke, fetch, _read):
        item = {'symbol': 'INFY', 'isin': 'INE009A01021'}
        schedule = {'enabled': True, 'items': {'INFY': item}, 'config': {'stocks': ['INFY']}}
        clock = datetime(2026, 11, 30, 15, 29, tzinfo=IST)
        paper.tick('orb-8-2', schedule, clock, 'test', {}, None)
        fetch.assert_not_called()
        clock = clock.replace(minute=30)
        paper.tick('orb-8-2', schedule, clock, 'test', {}, None)
        fetch.assert_called_once_with(item, clock, 'test', None)
        invoke.assert_not_called()

    def test_local_page_forwards_reads_and_writes_to_production(self):
        calls = []

        def handler(request):
            calls.append((str(request.url), request.headers['cookie'], request.headers['origin']))
            return httpx.Response(200, json={'storage': 'postgres'})

        with TestClient(create_app(transport=httpx.MockTransport(handler))) as client:
            client.cookies.set('trader_session', 'test')
            page = client.get('/intraday2')
            self.assertIn('Intraday2', page.text)
            self.assertEqual(client.get('/api/intraday2/options').json()['storage'], 'postgres')
            self.assertEqual(client.post('/api/intraday2/paper/start', json={'preset': 'orb-8-2', 'stocks': ['INFY']},
                                        headers={'X-Trader-Request': 'local-ui'}).status_code, 200)
        self.assertEqual(calls, [
            (PRODUCTION + '/api/intraday2/options', 'trader_session=test', PRODUCTION),
            (PRODUCTION + '/api/intraday2/paper/start', 'trader_session=test', PRODUCTION),
        ])

    @patch.object(intraday2.store, 'read', return_value=[])
    @patch.object(intraday2.data, 'require_database')
    @patch.object(intraday2.data, 'universe', return_value={'INFY': {'isin': 'INE009A01021'}})
    @patch.object(intraday2.data, 'coverage', return_value={'INE009A01021': ('2025-11-11', '2026-11-11')})
    def test_options_publish_only_simulator_presets(self, *_):
        values = intraday2.options()
        self.assertEqual(values['coverage']['INFY'], ('2025-11-11', '2026-11-11'))
        presets = values['presets']
        self.assertEqual(set(presets), {'ema-ha', 'orb-vwap-supertrend', 'sar-rsi', 'fib-zone'})
        self.assertEqual(presets['orb-vwap-supertrend']['settings']['stPeriod'], 8)
        self.assertEqual(presets['ema-ha']['settings']['strategy'], 'ema_ha')
        self.assertEqual(presets['sar-rsi']['settings']['s3TargetPct'], 1.8)
        self.assertEqual(presets['fib-zone']['settings']['s4TargetPct'], 2)

    @patch.object(intraday2, 'selected_items', side_effect=RuntimeError('preset validated'))
    def test_backtest_accepts_the_named_engine_only(self, _selected):
        request = dict(preset='sar-rsi', stocks=['INFY'], fromDate='2026-11-11', toDate='2026-11-11')
        with self.assertRaisesRegex(RuntimeError, 'preset validated'):
            intraday2.create(intraday2.RunRequest(**request, strategy='sar_rsi'))
        with self.assertRaises(intraday2.HTTPException) as exc:
            intraday2.create(intraday2.RunRequest(**request, strategy='orb_supertrend'))
        self.assertEqual(exc.exception.status_code, 422)
