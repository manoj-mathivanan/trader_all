import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from dashboard.api import intraday2
from dashboard.shared import create_app, PRODUCTION


class Intraday2Tests(unittest.TestCase):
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
    def test_options_publish_five_named_presets_and_database_coverage(self, *_):
        values = intraday2.options()
        self.assertEqual(values['coverage']['INFY'], ('2025-11-11', '2026-11-11'))
        self.assertEqual(len(values['presets']), 5)
        self.assertNotIn('custom', values['presets'])
        for info in values['presets'].values():
            self.assertTrue(info['name'])
            self.assertIn('VWAP', info['summary'])
