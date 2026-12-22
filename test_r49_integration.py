import os, tempfile, unittest
import pandas as pd
import r49_engine as E


def _write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


class TestMirrorRefExcluded(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.data, self.r49 = os.path.join(d, "r48"), os.path.join(d, "r49")
        _write(os.path.join(self.data, "universe", "actions_extra.csv"),
               [{"symbol": "1111", "ex_date": "2020-01-02", "ref_price": 10, "status": "verified"}])
        _write(os.path.join(self.r49, "actions", "events.csv"),
               [{"symbol": "2222", "ex_date": "2020-01-02", "ref_price": 20, "status": "mirror_only"},
                {"symbol": "3333", "ex_date": "2020-01-02", "ref_price": 30, "status": "official"}])

    def test_primary_uses_no_mirror_reference(self):
        refs, _, _ = E._ref_tables(self.data, self.r49)
        self.assertEqual(set(refs), {"3333"})

    def test_research_mode_may_use_mirror(self):
        refs, _, _ = E._ref_tables(self.data, self.r49, mirror=True)
        self.assertEqual(set(refs), {"1111", "2222", "3333"})


class TestTrustedFromLevelColumn(unittest.TestCase):
    def test_full_and_r48_carryover_only(self):
        r49 = tempfile.mkdtemp()
        _write(os.path.join(r49, "actions", "coverage.csv"),
               [{"symbol": "0050", "level": "partial", "reason": "沿用 R48 還原"},
                {"symbol": "1101", "level": "full", "reason": ""},
                {"symbol": "1102", "level": "partial", "reason": "有未解釋跳動"},
                {"symbol": "1103", "level": "unavailable", "reason": ""}])
        self.assertEqual(E.trusted_symbols(r49), {"0050", "1101"})


if __name__ == "__main__":
    unittest.main()


class TestResearchModeNotLimitedByOfficialTrust(unittest.TestCase):
    def test_research_dir_loads_every_research_file(self):
        self.assertIsNone(E.default_trusted("/nonexistent", "adjusted_research"))
        r49 = tempfile.mkdtemp()
        _write(os.path.join(r49, "actions", "coverage.csv"), [{"symbol": "1101", "level": "full", "reason": ""}])
        self.assertIsNone(E.default_trusted(r49, "adjusted_research"))
        self.assertEqual(E.default_trusted(r49, "adjusted"), {"1101"})
