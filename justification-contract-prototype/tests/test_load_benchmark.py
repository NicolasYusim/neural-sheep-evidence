import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from justification_contract.load_benchmark import Workload, profiles, run_case, run_sweep
from justification_contract.benchmark import run_benchmark
from justification_contract.model import Mode
from justification_contract.lifecycle_demo import run_lifecycle_demo


class LoadHarnessTests(unittest.TestCase):
    def test_representative_profiles_cover_declared_levels(self):
        ps=profiles('representative',40)
        self.assertEqual({p.claims for p in ps},{10,100,1000,10000})
        self.assertEqual({p.depth for p in ps},{1,5,20,50})
        self.assertEqual({p.change_rate for p in ps},{0,0.01,0.05,0.1,0.5})
        self.assertEqual({p.permits for p in ps},{1,10,100,1000})
        self.assertEqual({p.workers for p in ps},{1,4,16,32})
        for p in ps:p.validate()

    def test_small_load_is_admissible_in_all_compared_modes(self):
        for mode in (Mode.C,Mode.CACHED,Mode.D):
            with self.subTest(mode=mode):
                result=run_case(Workload(claims=10,depth=1,change_rate=0.1,permits=3,workers=4,operations=20),mode)
                row=result['summary']
                self.assertEqual(row['successful_tasks'],20)
                self.assertEqual(row['effects'],20)
                self.assertEqual(row['evidence_updates'],2)
                self.assertEqual(row['actual_claims'],10)
                self.assertIsNotNone(row['authorisation_ms_p99'])
                self.assertGreater(row['database_bytes_after_checkpoint'],0)

    def test_invalid_profile_is_rejected(self):
        for config in (Workload(claims=10,depth=20),Workload(workers=8),Workload(change_rate=1)):
            with self.assertRaises(ValueError):config.validate()

    def test_comparison_can_include_cached_baseline(self):
        with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
            report=run_benchmark(Path(tmp),repeats=1,depth=3,reuse=5,include_cached=True)
            self.assertEqual(len(report['trials']),55)
            cached=next(r for r in report['summary'] if r['mode']=='C_cached')
            self.assertEqual(cached['unsupported_executions'],0)
            self.assertEqual(cached['safe_operations_blocked'],2)

    def test_lifecycle_demo_has_no_resource_effect_and_restores_only_after_releases(self):
        with tempfile.TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
            report=run_lifecycle_demo(Path(tmp))
            self.assertEqual(report['resource_effects'],0)
            self.assertEqual(report['stages'][2]['permit']['status'],'suspended')
            self.assertEqual(report['stages'][4]['permit']['status'],'suspended')
            self.assertEqual(report['stages'][5]['permit']['status'],'suspended')
            self.assertEqual(report['stages'][6]['permit']['status'],'authorized')
            self.assertTrue(report['recheck']['cryptographic_checks_pass'])


if __name__=='__main__':unittest.main()
