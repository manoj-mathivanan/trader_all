import unittest
from scripts.check_intraday2_alignment import canonical_rows, compare, historical_comparison


class AlignmentInputsTest(unittest.TestCase):
    def sessions(self):
        return [dict(date=day,time=f'{m//60:02}:{m%60:02}',open=100,high=102,low=99,close=101,volume=10)
                for day in ('2026-12-03','2026-12-04') for m in range(555,930)]

    def test_sort_and_remove_identical_duplicates(self):
        rows=self.sessions()
        self.assertEqual(canonical_rows([*reversed(rows),dict(rows[0])],'2026-12-04'),rows)

    def test_conflicting_timestamp_requires_resolution(self):
        rows=self.sessions()
        with self.assertRaisesRegex(ValueError,'Conflicting candle'):
            canonical_rows([*rows,dict(rows[0],close=100)],'2026-12-04')

    def test_missing_minute_and_history_are_rejected(self):
        rows=self.sessions()
        for broken in (rows[:-1],rows[375:]):
            with self.assertRaises(ValueError): canonical_rows(broken,'2026-12-04')

    def test_invalid_prices_do_not_produce_a_parity_pass(self):
        for change in (dict(high=99),dict(volume=-1),dict(close=float('nan'))):
            rows=self.sessions(); rows[0].update(change)
            with self.assertRaises(ValueError): canonical_rows(rows,'2026-12-04')

    def test_price_roundoff_tolerance_does_not_hide_symbol_or_quantity_changes(self):
        a=[dict(symbol='A',entryPrice=100,qty=5)]
        self.assertFalse(compare(a,[dict(symbol='A',entryPrice=100+1e-10,qty=5)]))
        self.assertTrue(compare(a,[dict(symbol='B',entryPrice=100,qty=5)]))
        self.assertTrue(compare(a,[dict(symbol='A',entryPrice=100,qty=6)]))

    def test_original_ledger_matching_does_not_hide_a_minute_difference(self):
        actual=[dict(symbol='A',side='BUY',entryTime='2026-12-04 09:45',entryPrice=100,qty=5)]
        original=[dict(Symbol='A',Side='BUY',EntryTime='2026-12-04 09:44',entryPrice=100,qty=5)]
        result=historical_comparison(actual,original)
        self.assertEqual(result['stockDirectionMatches'],1)
        self.assertEqual(result['exactEntryMatches'],0)
        self.assertFalse(result['allEntriesMatch'])

    def test_missing_and_extra_stocks_are_reported_separately(self):
        actual=[dict(symbol='A',side='BUY',entryTime='2026-12-04 09:45',entryPrice=100,qty=5)]
        original=[dict(Symbol='B',Side='BUY',EntryTime='2026-12-04 09:45',entryPrice=100,qty=5)]
        result=historical_comparison(actual,original)
        self.assertEqual(result['missingFromReplay'],[dict(symbol='B',side='BUY')])
        self.assertEqual(result['extraInReplay'],[dict(symbol='A',side='BUY')])


if __name__=='__main__': unittest.main()
