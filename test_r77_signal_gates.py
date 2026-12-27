"""R77: actual scheduler/evaluator paths with synthetic sources and MemoryDB only."""
import unittest
from datetime import datetime
from unittest.mock import patch

import pandas as pd
import pe_quality as Q
import system_scheduler as S
import warroom_core as W
from r76_dryrun import TZ, MemoryDB, patched

NOW = datetime(2026, 12, 28, 13, 20, tzinfo=TZ)
CLOSED = {'2026-12-25'}
CMD = '查3.價值投資與循環'


def signal(**extra):
    return dict(dict(symbol='1101', price=50., ma5=60., ma10=60., ma60=40., vol_ratio=1.,
                score=-8, reasons=['synthetic'], is_overheated=False, inst_missing=False,
                price_stale=False, hist_gap=False, price_date='2026-12-28'), **extra)


def order(status='pending', **extra):
    return dict(id=1, symbol='1101', side='long', status=status, entry_date='2026-12-24',
                entry_price=49., shares=1, trade_type='swing', **extra)


class SignalGates(unittest.TestCase):
    def setUp(self):
        self.network = patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden')).start()
        self.addCleanup(patch.stopall)
        self.addCleanup(self.network.assert_not_called)

    def tail(self, row, sig):
        db = MemoryDB({'system_portfolio': [row], 'system_config': [
            {'config_key': 'today_gate_mode', 'config_value': 'bull'},
            {'config_key': 'today_gate_date', 'config_value': '2026-12-28'}]})
        with patched(S, NOW, {}, closed=CLOSED, compute_full_signal_for=lambda *a, **k: sig):
            S.stage_tail_entry(db)
        return row, db

    def test_history_gap_blocks_pending_but_keeps_order(self):
        row, db = self.tail(order(), signal(hist_gap=True))
        self.assertEqual(row['status'], 'pending')
        self.assertFalse(any(w['table'] == 'system_portfolio' and w['payload'].get('status') == 'holding'
                             for w in db.writes if isinstance(w.get('payload'), dict)))

    def test_complete_pending_still_enters(self):
        row, _ = self.tail(order(), signal())
        self.assertEqual(row['status'], 'holding')

    def test_history_gap_or_missing_inst_does_not_block_stop(self):
        for extra in ({'hist_gap': True}, {'inst_missing': True}):
            with self.subTest(extra=extra):
                row, _ = self.tail(order(status='holding'), signal(**extra))
                self.assertEqual(row['status'], 'closed')

    def test_stale_price_still_freezes_stop(self):
        row, _ = self.tail(order(status='holding'), signal(price_stale=True))
        self.assertEqual(row['status'], 'holding')

    def test_strict_unknown_absent_and_valid_quality(self):
        base = dict(value_score=90, landmine=False, rev_cycle_up=True)
        with patch.dict('os.environ', {'WARROOM_PE_STRICT': '1'}):
            self.assertFalse(W.evaluate_single_condition(CMD, base))
            self.assertFalse(W.evaluate_single_condition(CMD, dict(base, pe_quality=Q.describe_pe_history(None))))
            today = pd.Timestamp.now(tz='Asia/Taipei').strftime('%Y-%m-%d')
            good = Q.describe_pe_history(pd.DataFrame([{'date': today, 'PER': 10.}]))
            self.assertTrue(W.evaluate_single_condition(CMD, dict(base, pe_quality=good)))
        with patch.dict('os.environ', {'WARROOM_PE_STRICT': ''}):
            self.assertTrue(W.evaluate_single_condition(CMD, base))

    def test_actual_scheduler_propagates_quality_and_defaults_on_failure(self):
        days = pd.bdate_range(end='2026-12-24', periods=70)
        bars = pd.DataFrame(dict(Open=50., High=51., Low=49., Close=50., Volume=1000.), index=days)
        q = Q.describe_pe_history(pd.DataFrame([{'date': '2026-12-24', 'PER': 0.}]))
        missing = Q.describe_pe_history(None)
        result = dict(landmine=False, pe_hist_df=None, score_delta=0, pe_quality=q)
        def unavailable(*a, **k):
            raise RuntimeError('synthetic PE failure')
        for pe_result, expected in ((lambda *a, **k: result, q), (unavailable, missing),
                          (lambda *a, **k: dict(landmine=False, pe_hist_df=None, score_delta=0), missing)):
            with self.subTest(pe_result=pe_result):
                with patched(S, datetime(2026, 12, 24, 22, tzinfo=TZ), {'1101': bars}, closed=CLOSED,
                             fetch_institutional_history=lambda *a, **k: None,
                             fetch_revenue_history_lagged=lambda *a, **k: None,
                             fetch_latest_real_eps=lambda *a, **k: None,
                             compute_landmine_flag=pe_result):
                    card = S.compute_full_signal_for('1101', sb=MemoryDB({}))
                self.assertEqual(card['pe_quality'], expected)
                # Give the downstream condition every other requirement; PE alone must block.
                card.update(value_score=90, rev_cycle_up=True, inst_missing=False)
                with patch.dict('os.environ', {'WARROOM_PE_STRICT': '1'}):
                    self.assertFalse(W.evaluate_single_condition(CMD, card))
                with patch.dict('os.environ', {'WARROOM_PE_STRICT': ''}):
                    self.assertTrue(W.evaluate_single_condition(CMD, card))


if __name__ == '__main__':
    unittest.main()
