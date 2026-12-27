"""R77: execute real PE consumers against a fixed clock and synthetic history."""
import datetime as dt
import os
import unittest
from unittest.mock import patch

import pandas as pd
import pe_quality as Q
import warroom_core as W


class Freshness(unittest.TestCase):
    def history(self, state):
        end = dt.date(2026, 12, 24) if state != 'stale' else dt.date(2026, 10, 1)
        rows = [{'date': (end - dt.timedelta(days=79-i)).isoformat(), 'PER': 10.0+i/2} for i in range(80)]
        if state == 'missing':
            rows[-1]['PER'] = None
        return pd.DataFrame(rows)

    def setUp(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 24, tzinfo=tz)
        self.clock = patch.object(Q, 'datetime', Clock)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_river_fresh_stale_and_missing(self):
        for state in ('fresh', 'stale', 'missing'):
            with self.subTest(state=state), patch.object(W, 'fetch_pe_history', return_value=self.history(state)):
                result = W.compute_valuation_river('TEST', None)
                self.assertGreaterEqual(result['n_days'], 60)
                if state == 'fresh':
                    self.assertIsNotNone(result['today_pe'])
                    self.assertEqual(result['verdict'], '高估')
                else:
                    self.assertIsNone(result['today_pe'])
                    self.assertEqual(result['verdict'], '無法判定')
                    self.assertEqual(Q.problem(result['pe_quality']), state)

    def test_strict_landmine_blocks_stale_and_missing(self):
        for state in ('fresh', 'stale', 'missing'):
            with self.subTest(state=state), patch.dict(os.environ, {'WARROOM_PE_STRICT':'1'}):
                result = W.compute_landmine_flag('TEST', 100, -5, -10, pe_hist_df=self.history(state))
                self.assertEqual(result['landmine'], state == 'fresh')
                if state != 'fresh':
                    self.assertIsNone(result['pe'])
                    self.assertEqual(result['score_delta'], 0)
                    self.assertEqual(Q.problem(result['pe_quality']), state)

    def test_strict_off_preserves_legacy_positive_fallback(self):
        for state in ('fresh', 'stale', 'missing'):
            with self.subTest(state=state), patch.dict(os.environ, {'WARROOM_PE_STRICT':'0'}):
                result = W.compute_landmine_flag('TEST', 100, -5, -10, pe_hist_df=self.history(state))
                self.assertTrue(result['landmine'])
                self.assertIsNotNone(result['pe'])


if __name__ == '__main__':
    unittest.main()
