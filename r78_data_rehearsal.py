"""Synthetic rollback rehearsal; ephemeral PG via Unix socket only. Never production."""
from pathlib import Path
import unittest
import json
import tempfile
import os
import subprocess
from urllib.parse import urlparse
from scripts.r76_isolated.local_pg import Cluster, bindir
from r78_data_freeze import freeze, rollback_preview
from r78_data_pool_report import report


class ServicePG:
    """CI synthetic DB only: loopback host, fixed isolated database, explicit opt in."""
    def __init__(self):
        self.dsn = os.environ['R78_TEST_PG_DSN']
        u = urlparse(self.dsn)
        if u.hostname not in ('127.0.0.1', 'localhost') or u.path != '/r78_rehearsal':
            raise ValueError('Only local r78_rehearsal database allowed')
    def sql(self, text):
        p = subprocess.run(['psql', self.dsn, '-XqAt', '-v', 'ON_ERROR_STOP=1'], input=text,
                           capture_output=True, text=True)
        if p.returncode:
            raise RuntimeError('isolated SQL failed: ' + p.stderr)
        return p.stdout
    def file(self, path):
        return self.sql(Path(path).read_text())
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.sql('drop schema if exists r78_data_rehearsal cascade')


class Rollback(unittest.TestCase):
    @unittest.skipUnless(bindir() or os.environ.get('R78_TEST_PG_DSN'), "PG binary unavailable; SQL rehearsal pending")
    def test_frozen_images_stage_mutation_conflicts_and_idempotence(self):
        with (ServicePG() if os.environ.get('R78_TEST_PG_DSN') else Cluster(migrate=False)) as pg:
            pg.file(str(Path(__file__).with_name('r78_data_rollback.sql')))
            pg.sql("insert into r78_data_rehearsal.target values('d','a',1,2,1,'old'); insert into r78_data_rehearsal.stage values('d','a',1,2,3,'fixed'),('d','b',4,5,6,'inserted'),('d','c',7,8,9,'inserted')")
            self.assertEqual(pg.sql('select r78_data_rehearsal.apply()').strip(), '3')
            self.assertEqual(pg.sql('select r78_data_rehearsal.apply()').strip(), '0')
            pg.sql("update r78_data_rehearsal.stage set dealer_buy=999; update r78_data_rehearsal.target set note='later writer' where symbol='c'")
            self.assertEqual(pg.sql('select * from r78_data_rehearsal.rollback()').strip(), '1|1|1')
            self.assertEqual(pg.sql('select * from r78_data_rehearsal.rollback()').strip(), '0|0|1')
            self.assertEqual(pg.sql("select dealer_buy from r78_data_rehearsal.target where symbol='a'").strip(), '1')
            self.assertEqual(pg.sql("select note from r78_data_rehearsal.target where symbol='c'").strip(), 'later writer')
            with self.assertRaises(Exception):
                pg.sql('delete from r78_data_rehearsal.journal')
            self.assertEqual(pg.sql('select count(*) from r78_data_rehearsal.journal').strip(), '3')

    def test_synthetic_frozen_plan(self):
        plan = [dict(key=['d','a'], before={'v':1}, after={'v':3}),
                dict(key=['d','b'], before=None, after={'v':6}),
                dict(key=['d','c'], before=None, after={'v':9})]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'frozen.json'
            freeze(plan,p)
            with self.assertRaises(FileExistsError):
                freeze(plan,p)
            frozen = json.loads(p.read_text())
            plan[0]['after']['v'] = 999  # mutable upstream plan cannot affect frozen file
            out, counts = rollback_preview({('d','a'):{'v':3},('d','b'):{'v':6},('d','c'):{'v':10}},frozen)
            self.assertEqual(counts,dict(restored=1,removed=1,unchanged=0,conflicts=1))
            self.assertEqual(out,{('d','a'):{'v':1},('d','c'):{'v':10}})
            _, again = rollback_preview(out,frozen)
            self.assertEqual(again,dict(restored=0,removed=0,unchanged=2,conflicts=1))

    def test_pool_conservation_and_unknown(self):
        u = [dict(date='d',market='TSE',symbol=str(i)) for i in range(3)]
        d = [dict(u[0],state='candidate',reason='all_gates_pass',evidence='synthetic:1'),
             dict(u[1],state='rejected',reason='hist_gap',evidence='synthetic:2')]
        r = report(dict(universe=u,decisions=d,scope='synthetic:3'))
        self.assertEqual(r['counts'],dict(candidate=1,rejected=1,unknown=1))
        self.assertEqual(len(r['rows']),3)
        self.assertFalse(r['complete'])
        with self.assertRaises(ValueError):
            report(dict(universe=u,decisions=d+d[:1]))
        with self.assertRaises(ValueError):
            report(dict(universe=u[:1],decisions=d))


if __name__ == '__main__':
    unittest.main(verbosity=2)
