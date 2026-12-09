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
    @patch.object(paper.store, 'write')
    @patch.object(paper.store, 'read')
    @patch.object(paper, 'warmup', return_value=[])
    @patch.object(paper.intraday2_runner, 'invoke')
    def test_running_session_keeps_its_config_when_next_session_schedule_changes(self, invoke, warmup, read, write):
        day = '2026-12-09'
        base = paper.key('orb-fifo')
        old_config = dict(stocks=['INFY'], timeframeMins=15, fifoCount=4,
                          paperStart=555, paperEntryMinutes=[555,570])
        old = dict(status='running', candleCount=16, config=old_config)
        schedule = dict(enabled=True, enabledAt=day+'T09:15:00+05:30',
                        config=dict(old_config, fifoCount=5, indicatorHistory='session'),
                        items={'INFY':dict(symbol='INFY',isin='TEST')})
        read.side_effect = lambda name, default=None: old if name==base+'/sessions/'+day else schedule if name==base else default
        invoke.side_effect = lambda config, inputs: dict(config=config, positions=[])
        clock = datetime.fromisoformat(day+'T09:46:00').replace(tzinfo=IST)
        paper.tick('orb-fifo',schedule,clock,'unused',{'TEST':[{} for _ in range(31)]},None)
        used = invoke.call_args.args[0]
        self.assertEqual(used['fifoCount'],4)
        self.assertNotIn('indicatorHistory',used)
        self.assertEqual(used['paperEntryMinutes'],[555,570,585])

    def setUp(self):
        keys = patch.object(paper.store, 'keys', return_value=[])
        keys.start()
        self.addCleanup(keys.stop)

    @patch.object(paper.accounts, 'enabled', return_value=True)
    @patch.object(paper.accounts, 'users', return_value=[{'username': 'manoj', 'enabled': True}])
    @patch.object(paper.store, 'keys', return_value=[
        'users/manoj/live/intraday2/paper/orb-7-1',
        'users/manoj/live/intraday2/paper/orb-7-1/sessions/2026-12-02',
        'users/other/live/intraday2/paper/orb-8-2'])
    @patch.object(paper.store, 'read')
    @patch.object(paper.store, 'token', return_value='test')
    @patch.object(paper, 'tick')
    def test_scheduler_resumes_removed_preset_for_its_owner(self, tick, token, read, keys, users, enabled):
        saved = {'enabled': True}
        read.side_effect = lambda name, default=None: saved if name == paper.key('orb-7-1') else default
        clock = datetime.fromisoformat('2026-12-03T09:31:00').replace(tzinfo=IST)
        paper.statuses(intraday2.PRESETS, clock, {}, Event(), None)
        tick.assert_called_once_with('orb-7-1', saved, clock, 'test', {}, None)
        keys.assert_called_once_with('users/manoj/live/intraday2/paper/')

    @patch.object(paper, 'saved_presets', return_value=['orb-7-1'])
    @patch.object(intraday2.store, 'read', return_value={'config': {
        'strategy': 'orb_supertrend', 'stPeriod': 7, 's2TargetPct': .7,
        'capital': 100000, 'stocks': ['INFY']}})
    def test_saved_preset_remains_accessible_with_original_settings(self, read, saved):
        info = intraday2.preset_info('orb-7-1')
        self.assertTrue(info['saved'])
        self.assertEqual(info['settings']['stPeriod'], 7)
        self.assertEqual(info['settings']['s2TargetPct'], .7)
        self.assertEqual(info['settings']['capital'], 100000)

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
        self.assertEqual(set(presets), {'orb-vwap-supertrend', 'orb-fifo', 'open-volatile'})
        self.assertEqual(presets['orb-vwap-supertrend']['settings']['stPeriod'], 8)
        self.assertEqual(presets['orb-vwap-supertrend']['settings']['universeFilter'], 'top2_gap')
        self.assertEqual(presets['orb-fifo']['settings']['universeFilter'], 'fifo')
        self.assertEqual(presets['orb-fifo']['settings']['fifoCount'], 5)
        gap = presets['orb-vwap-supertrend']['settings']
        self.assertEqual(gap['gapTiming'], 'open_915')
        self.assertEqual(gap['rvolMode'], 'off')
        self.assertFalse(gap['rescan3m'])
        self.assertEqual(gap['entryFillMode'], 'next_open')
        self.assertEqual(gap['indicatorHistory'], 'session')
        self.assertEqual(gap['gapCapitalMode'], 'per_stock')
        self.assertEqual(presets['orb-fifo']['settings']['indicatorHistory'], 'session')
        self.assertEqual(presets['orb-fifo']['settings']['fifoTieBreak'], 'universe')
        self.assertEqual(presets['open-volatile']['settings']['strategy'], 'open_volatile')
        self.assertEqual(presets['open-volatile']['settings']['s5ReverseSecs'], 30)

    def test_retired_presets_cannot_start_new_sessions(self):
        for preset in ('ema-ha', 'sar-rsi', 'fib-zone'):
            with self.assertRaises(intraday2.HTTPException):
                intraday2.active_preset(preset)

    def test_selection_rule_cannot_bypass_preset(self):
        for preset, selection in [('orb-fifo','top2_gap'), ('orb-vwap-supertrend','fifo'),
                                  ('orb-vwap-supertrend','all')]:
            with self.assertRaises(intraday2.HTTPException) as exc:
                intraday2.create(intraday2.RunRequest(preset=preset, universeFilter=selection,
                    stocks=['INFY'], fromDate='2026-11-11', toDate='2026-11-11'))
            self.assertEqual(exc.exception.status_code, 422)

    @patch.object(intraday2, 'selected_items', side_effect=RuntimeError('preset validated'))
    def test_backtest_accepts_the_named_engine_only(self, _selected):
        request = dict(preset='orb-fifo', stocks=['INFY'], fromDate='2026-11-11', toDate='2026-11-11')
        with self.assertRaisesRegex(RuntimeError, 'preset validated'):
            intraday2.create(intraday2.RunRequest(**request, strategy='orb_supertrend', universeFilter='fifo'))
        with self.assertRaises(intraday2.HTTPException) as exc:
            intraday2.create(intraday2.RunRequest(**request, strategy='ema_ha', universeFilter='fifo'))
        self.assertEqual(exc.exception.status_code, 422)
