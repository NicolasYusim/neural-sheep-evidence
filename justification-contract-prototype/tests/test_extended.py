from __future__ import annotations
import contextlib
from dataclasses import replace
import io
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from justification_contract.benchmark import run_benchmark
from justification_contract.demo import run_demo
from justification_contract.engine import Controller
from justification_contract.fixtures import TARGET, build_fixture, observe_outcome
from justification_contract.model import ClaimRef, ContractError, Mode
from justification_contract.store import Store


class ExtendedContractTests(unittest.TestCase):
    def test_unknown_and_rejected_are_not_verified(self):
        f = build_fixture()
        try:
            for status in ("unknown", "rejected"):
                ref = ClaimRef(status + "-report", 1)
                f.register(f.report(ref, verification_status=status))
                self.assertEqual(f.controller.claim(ref)["verification_status"], status)
                self.assertEqual(f.controller.claim(ref)["validity_status"], "active")
                with self.assertRaises(ContractError):
                    f.grant(permit_id=status + "-permit", rate=ref)
        finally:
            f.close()

    def test_withdrawn_basis_version_cannot_be_resurrected(self):
        f = build_fixture()
        try:
            f.controller.change_basis("basis:test-suite-v3", "revoked", "known flaw")
            with self.assertRaises(ContractError):
                f.controller.change_basis("basis:test-suite-v3", "active", "try again")
        finally:
            f.close()

    def test_all_alternatives_withdrawn_blocks_operation(self):
        f = build_fixture(alternative=True)
        try:
            f.grant()
            f.controller.change_basis("basis:test-suite-v3", "revoked", "first flaw")
            f.controller.change_basis("basis:test-suite-alternative", "revoked", "second flaw")
            self.assertEqual(f.controller.permit("permit-41")["status"], "revoked")
        finally:
            f.close()

    def test_expired_evidence_cannot_get_a_new_permit(self):
        f = build_fixture()
        try:
            f.clock.advance(3601)
            with self.assertRaisesRegex(ContractError, "freshness"):
                f.grant()
        finally:
            f.close()

    def test_claims_and_permits_are_immutable_but_validity_is_a_projection(self):
        f = build_fixture()
        try:
            f.grant()
            with self.assertRaises(sqlite3.IntegrityError):
                with f.store.transaction():
                    f.controller.db.execute("UPDATE permits SET data='{}' WHERE id='permit-41'")
            f.controller.change_basis("basis:test-suite-v3", "revoked", "defect")
            events = f.controller.events()
            self.assertTrue(any(e["kind"] == "verification_recorded" for e in events))
            self.assertTrue(any(e["kind"] == "claim_validity_changed" for e in events))
        finally:
            f.close()

    def test_unauthorised_reconciliation_is_rejected(self):
        f = build_fixture()
        try:
            f.grant()
            f.controller.execute("permit-41", "deploy-worker-7")
            with self.assertRaises(ContractError):
                f.controller.reconcile("permit-41", "wrong-executor")
        finally:
            f.close()

    def test_reconciliation_cannot_substitute_another_intent(self):
        f = build_fixture()
        try:
            f.grant()
            f.controller.execute("permit-41", "deploy-worker-7")
            from justification_contract.fixtures import ARTIFACT, PARAMETERS
            f.controller.authorise(
                permit_id="different-intent", executor_id="deploy-worker-7", operation_id="deploy-41",
                action="deploy", target=TARGET, artifact_digest=ARTIFACT,
                parameters={**PARAMETERS, "strategy": "rolling"}, claims=(f.rate, f.readiness))
            with self.assertRaisesRegex(ContractError, "different immutable intent"):
                f.controller.reconcile("different-intent", "deploy-worker-7")
        finally:
            f.close()

    def test_export_matches_claim_view_for_unknown_claim(self):
        f = build_fixture()
        try:
            ref = ClaimRef("unknown-observation", 1)
            f.register(f.report(ref, verification_status="unknown"))
            exported = next(r for r in f.controller.export()["claims"] if r["claim_id"] == ref.claim_id)
            self.assertEqual(exported, f.controller.claim(ref))
        finally:
            f.close()

    def test_unauthorised_delegation_is_rejected(self):
        f = build_fixture()
        try:
            f.grant()
            with self.assertRaises(ContractError):
                f.controller.delegate("permit-41", "wrong-parent", "child", "p-child")
        finally:
            f.close()

    def test_grandparent_revocation_is_checked_in_every_mode(self):
        for mode in Mode:
            f = build_fixture(mode)
            try:
                f.grant()
                c = f.controller
                c.delegate("permit-41", "deploy-worker-7", "child", "p-child")
                c.delegate("p-child", "child", "grandchild", "p-grandchild")
                c.revoke_permit("permit-41", "root permission withdrawn")
                with self.assertRaises(ContractError):
                    c.execute("p-grandchild", "grandchild")
            finally:
                f.close()

    def test_permit_expiring_during_check_cannot_commit(self):
        f = build_fixture()
        try:
            f.grant()
            original = f.controller._grounds
            def slow_check(*args, **kwargs):
                original(*args, **kwargs)
                f.clock.advance(6)
            with patch.object(f.controller, "_grounds", side_effect=slow_check):
                with self.assertRaisesRegex(ContractError, "during revalidation"):
                    f.controller.execute("permit-41", "deploy-worker-7")
            self.assertEqual(f.controller.resource(TARGET)["version"], 1)
        finally:
            f.close()

    def test_outcome_check_detects_changed_external_state(self):
        f = build_fixture()
        try:
            f.grant()
            f.controller.execute("permit-41", "deploy-worker-7")
            f.controller.external_change(TARGET, "prod-cfg-43")
            ref = observe_outcome(f, "permit-41")
            self.assertEqual(f.controller.claim(ref)["verification_status"], "unknown")
        finally:
            f.close()

    def test_concurrent_revocation_and_execution_have_a_local_serial_order(self):
        # Either execution commits first (and later gets a review event), or the
        # withdrawal commits first and execution must be denied. No claim about a remote API.
        for _ in range(5):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "race.sqlite"
                f = build_fixture(path=path)
                f.grant()
                other_store = Store(path)
                other = Controller(other_store, Mode.D, f.clock)
                barrier = threading.Barrier(2)
                failures = []
                def revoke():
                    barrier.wait()
                    try:
                        other.change_basis("basis:test-suite-v3", "revoked", "race drill")
                    except BaseException as exc:
                        failures.append(exc)
                t = threading.Thread(target=revoke)
                t.start()
                barrier.wait()
                try:
                    try:
                        f.controller.execute("permit-41", "deploy-worker-7")
                    except ContractError:
                        pass
                    t.join(timeout=5)
                    self.assertFalse(t.is_alive())
                    self.assertFalse(failures)
                    events = f.controller.events()
                    revocation = next(e["sequence"] for e in events if e["kind"] == "basis_revoked")
                    committed = [e["sequence"] for e in events if e["kind"] == "operation_executed"]
                    if committed:
                        self.assertLess(committed[0], revocation)
                    else:
                        self.assertEqual(f.controller.resource(TARGET)["version"], 1)
                finally:
                    t.join()
                    other_store.close()
                    f.close()

    def test_demo_produces_audit_and_persistent_database(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            result = run_demo(Path(tmp))
            self.assertEqual(len(result["operations"]), 1)
            self.assertTrue((Path(tmp) / "demo.sqlite").is_file())
            self.assertTrue((Path(tmp) / "dependencies.dot").is_file())
            with self.assertRaises(ContractError):
                run_demo(Path(tmp))

    def test_benchmark_does_not_manufacture_a_safety_advantage_for_d(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            report = run_benchmark(Path(tmp), repeats=1, depth=2, reuse=3)
            rows = {r["mode"]: r for r in report["summary"]}
            self.assertEqual(rows["A"]["unsupported_executions"], 4)
            for mode in ("B", "C", "D"):
                self.assertEqual(rows[mode]["unsupported_executions"], 0)
            self.assertEqual(rows["C"]["safe_operations_blocked"], rows["D"]["safe_operations_blocked"])
            self.assertEqual(len(report["trials"]), 44)


if __name__ == "__main__":
    unittest.main()
