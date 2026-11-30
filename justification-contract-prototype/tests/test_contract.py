from __future__ import annotations
from dataclasses import replace
import concurrent.futures
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from justification_contract.engine import Controller
from justification_contract.fixtures import (
    ARTIFACT, CI_KEY, OTHER_ARTIFACT, PARAMETERS, TARGET, build_fixture, observe_outcome, run_limiter_test,
)
from justification_contract.model import ClaimRef, ContractError, Mode, Policy, RequiredClaim, UncertainOutcome
from justification_contract.store import Store


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.f = build_fixture()
        self.c = self.f.controller

    def tearDown(self):
        self.f.close()

    def test_verified_claim_has_separate_active_validity(self):
        row = self.c.claim(self.f.rate)
        self.assertEqual((row["verification_status"], row["validity_status"], row["revision"]), ("verified", "active", 1))

    def test_proposal_cannot_authorise(self):
        ref = ClaimRef("unverified", 1)
        self.c.propose(ref, "rate_limit_enforced_in_test_env", "api-service", ARTIFACT)
        with self.assertRaises(ContractError):
            self.f.grant(rate=ref)
        self.assertEqual(self.c.claim(ref)["verification_status"], "proposed")

    def test_forged_verified_field_rejected(self):
        report = self.f.report(ClaimRef("forged", 1))
        with self.assertRaisesRegex(ContractError, "signature"):
            self.c.record_verification(report, "0" * 64)

    def test_signed_report_cannot_be_tampered(self):
        report = self.f.report(ClaimRef("tampered", 1))
        sig = report.sign(CI_KEY)
        with self.assertRaises(ContractError):
            self.c.record_verification(replace(report, artifact_digest=OTHER_ARTIFACT), sig)

    def test_verifier_statement_scope(self):
        report = self.f.report(ClaimRef("outside-scope", 1), statement="deployed_artifact_matches_request")
        with self.assertRaisesRegex(ContractError, "scope"):
            self.f.register(report)

    def test_revoked_verifier_cannot_sign_new_claims(self):
        self.c.change_basis("basis:verifier.ci-runner-v3", "revoked", "key compromised")
        with self.assertRaises(ContractError):
            self.f.register(self.f.report(ClaimRef("new-report", 1)))

    def test_future_timestamp_rejected(self):
        report = self.f.report(ClaimRef("future", 1), verification_time=self.f.clock.now() + 1)
        with self.assertRaises(ContractError):
            self.f.register(report)

    def test_no_forward_references_or_cycles(self):
        report = self.f.report(ClaimRef("cycle", 1), support="claim:cycle@1")
        with self.assertRaises(ContractError):
            self.f.register(report)

    def test_empty_dependency_rule_rejected(self):
        report = self.f.report(ClaimRef("empty", 1), support={"all_of": []})
        with self.assertRaises(ContractError):
            self.f.register(report)

    def test_sql_claim_revisions_are_immutable(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.f.store.transaction():
                self.c.db.execute("UPDATE claims SET data='{}' WHERE key=?", (self.f.rate.key,))

    def test_reverification_requires_next_revision(self):
        with self.assertRaises(ContractError):
            self.f.register(self.f.report(self.f.rate))
        with self.assertRaises(ContractError):
            self.f.register(self.f.report(ClaimRef("claim-184", 3)))

    def test_old_permit_does_not_follow_latest_revision(self):
        self.f.grant()
        self.c.change_basis("basis:test-suite-v3", "revoked", "bad test")
        self.c.add_basis("test-suite-v4")
        new = ClaimRef("claim-184", 2)
        self.f.register(self.f.report(new, suite="test-suite-v4"))
        self.assertEqual(self.c.claim(new)["validity_status"], "active")
        self.assertEqual(self.c.permit("permit-41")["status"], "revoked")
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "deploy-worker-7")
        self.f.grant("permit-42", "deploy-42", new)
        self.assertEqual(self.c.execute("permit-42", "deploy-worker-7")["execution_status"], "executed")

    def test_verification_history_survives_revocation(self):
        self.f.grant()
        self.c.change_basis("basis:test-suite-v3", "revoked", "defect")
        row = self.c.claim(self.f.rate)
        self.assertEqual(row["verification_status"], "verified")
        self.assertEqual(row["validity_status"], "revoked")
        events = [e["kind"] for e in self.c.events()]
        self.assertIn("permit_suspended", events)
        self.assertIn("permit_revoked", events)

    def test_mandatory_readiness_cannot_be_omitted(self):
        with self.assertRaises(ContractError):
            self.c.authorise(permit_id="missing", executor_id="deploy-worker-7", operation_id="op",
                             action="deploy", target=TARGET, artifact_digest=ARTIFACT,
                             parameters=PARAMETERS, claims=(self.f.rate,))

    def test_artifact_mismatch(self):
        with self.assertRaises(ContractError):
            self.c.authorise(permit_id="mismatch", executor_id="deploy-worker-7", operation_id="op",
                             action="deploy", target=TARGET, artifact_digest=OTHER_ARTIFACT,
                             parameters=PARAMETERS, claims=(self.f.rate, self.f.readiness))

    def test_environment_cannot_be_assumed_equivalent(self):
        report = self.f.report(ClaimRef("wrong-env", 1), environment="production")
        self.f.register(report)
        with self.assertRaises(ContractError):
            self.f.grant(rate=report.ref)

    def test_unapproved_parameters_denied(self):
        with self.assertRaises(ContractError):
            self.c.authorise(permit_id="wrong-params", executor_id="deploy-worker-7", operation_id="op",
                             action="deploy", target=TARGET, artifact_digest=ARTIFACT,
                             parameters={**PARAMETERS, "ignore_errors": "true"}, claims=(self.f.rate, self.f.readiness))

    def test_wrong_executor_is_blocked(self):
        self.f.grant()
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "another-worker")

    def test_changed_parameters_are_blocked(self):
        self.f.grant()
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "deploy-worker-7", parameters={**PARAMETERS, "strategy": "rolling"})

    def test_changed_artifact_at_execution_is_blocked(self):
        self.f.grant()
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "deploy-worker-7", artifact_digest=OTHER_ARTIFACT)

    def test_expired_permit_denied(self):
        self.f.grant()
        self.f.clock.advance(6)
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "deploy-worker-7")
        self.assertEqual(self.c.permit("permit-41")["status"], "expired")

    def test_suspension_requires_explicit_reassessment(self):
        self.f.grant()
        self.c.suspend_permit("permit-41", "operator review")
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "deploy-worker-7")
        self.c.resume_permit("permit-41")
        self.assertEqual(self.c.permit("permit-41")["status"], "authorized")

    def test_revoked_permit_cannot_resume(self):
        self.f.grant()
        self.c.revoke_permit("permit-41", "operator withdrawal")
        with self.assertRaises(ContractError):
            self.c.resume_permit("permit-41")

    def test_registry_partition_fails_closed(self):
        self.f.grant()
        self.c.set_registry_available(False)
        with self.assertRaisesRegex(ContractError, "unavailable"):
            self.c.execute("permit-41", "deploy-worker-7")
        self.assertEqual(self.c.resource(TARGET)["version"], 1)

    def test_resource_compare_and_set_blocks_stale_preconditions(self):
        self.f.grant()
        self.c.external_change(TARGET, "prod-cfg-43")
        with self.assertRaisesRegex(ContractError, "precondition"):
            self.c.execute("permit-41", "deploy-worker-7")

    def test_lost_ack_replay_has_one_effect(self):
        self.f.grant()
        with self.assertRaises(UncertainOutcome):
            self.c.execute("permit-41", "deploy-worker-7", lose_ack=True)
        receipt = self.c.reconcile("permit-41", "deploy-worker-7")
        self.assertEqual(receipt["execution_status"], "executed")
        result = self.c.execute("permit-41", "deploy-worker-7")
        self.assertTrue(result["replayed"])
        self.assertEqual(self.c.resource(TARGET)["version"], 2)
        self.assertEqual(self.c.metrics.resource_effects, 1)

    def test_reconcile_unknown_does_not_execute(self):
        self.f.grant()
        self.assertEqual(self.c.reconcile("permit-41", "deploy-worker-7")["execution_status"], "unknown")
        self.assertEqual(self.c.resource(TARGET)["version"], 1)

    def test_receipt_read_after_evidence_revocation_is_not_execution(self):
        self.f.grant()
        self.c.execute("permit-41", "deploy-worker-7")
        self.c.change_basis("basis:test-suite-v3", "revoked", "defect after deployment")
        self.assertTrue(self.c.execute("permit-41", "deploy-worker-7")["replayed"])
        self.assertEqual(self.c.resource(TARGET)["version"], 2)
        self.assertIn("completed_operation_needs_review", [e["kind"] for e in self.c.events()])

    def test_same_key_different_intent_rejected(self):
        self.f.grant()
        self.c.execute("permit-41", "deploy-worker-7")
        self.f.grant("permit-42", "deploy-42", idempotency_key="deploy-41")
        with self.assertRaisesRegex(ContractError, "Idempotency key"):
            self.c.execute("permit-42", "deploy-worker-7")

    def test_new_key_does_not_repeat_same_operation(self):
        self.f.grant()
        self.c.execute("permit-41", "deploy-worker-7")
        self.f.grant("permit-42", "deploy-41", idempotency_key="new-key")
        with self.assertRaisesRegex(ContractError, "Logical operation"):
            self.c.execute("permit-42", "deploy-worker-7")

    def test_resource_crash_rolls_back_effect_and_receipt(self):
        self.f.grant()
        with self.assertRaises(RuntimeError):
            self.c.execute("permit-41", "deploy-worker-7", crash_before_commit=True)
        self.assertEqual(self.c.resource(TARGET)["version"], 1)
        self.assertEqual(self.c.reconcile("permit-41", "deploy-worker-7")["execution_status"], "unknown")
        self.assertEqual(self.c.permit("permit-41")["status"], "authorized")
        self.c.execute("permit-41", "deploy-worker-7")
        self.assertEqual(self.c.resource(TARGET)["version"], 2)

    def test_outcome_is_a_new_claim(self):
        self.f.grant()
        receipt = self.c.execute("permit-41", "deploy-worker-7")
        self.assertFalse(receipt["outcome_verified"])
        ref = observe_outcome(self.f, "permit-41")
        outcome = self.c.claim(ref)
        self.assertEqual(outcome["statement"], "deployed_artifact_matches_request")
        self.assertEqual(outcome["operation_id"], "deploy-41")
        self.assertEqual(outcome["verification_status"], "verified")

    def test_acl_revocation_blocks_execution(self):
        self.f.grant()
        self.c.remove_acl("deploy-worker-7", "deploy", TARGET)
        with self.assertRaises(ContractError):
            self.c.execute("permit-41", "deploy-worker-7")

    def test_policy_version_change_invalidates_old_permit(self):
        self.f.grant()
        new = Policy("deploy-policy-v8", "deploy", TARGET, "api-service",
                     (RequiredClaim("rate_limit_enforced_in_test_env", "test-env-12"),),
                     {"config_version": ("prod-cfg-42",), "strategy": ("canary",)})
        self.c.add_policy(new)
        self.assertEqual(self.c.permit("permit-41")["status"], "revoked")

    def test_narrow_delegation_shares_single_effect_budget(self):
        self.f.grant()
        self.c.delegate("permit-41", "deploy-worker-7", "child-1", "child-permit-1")
        self.c.delegate("permit-41", "deploy-worker-7", "child-2", "child-permit-2")
        self.c.execute("child-permit-1", "child-1")
        result = self.c.execute("child-permit-2", "child-2")
        self.assertTrue(result["replayed"])
        self.assertEqual(self.c.metrics.resource_effects, 1)
        self.assertEqual(self.c.permit("permit-41")["status"], "consumed")

    def test_delegation_cannot_extend_ttl(self):
        self.f.grant()
        with self.assertRaises(ContractError):
            self.c.delegate("permit-41", "deploy-worker-7", "child", "child-permit", ttl=10)

    def test_parent_revocation_propagates(self):
        self.f.grant()
        self.c.delegate("permit-41", "deploy-worker-7", "child", "child-permit")
        self.c.revoke_permit("permit-41", "withdrawal")
        with self.assertRaises(ContractError):
            self.c.execute("child-permit", "child")

    def test_counter_evidence_prevents_authorisation(self):
        counter = ClaimRef("counter", 1)
        self.f.register(self.f.report(counter, statement="counter_claim"))
        ref = ClaimRef("conflicted", 1)
        self.f.register(self.f.report(ref, contradicts=(counter.key,)))
        with self.assertRaises(ContractError):
            self.f.grant(rate=ref)
        self.c.revoke_claim(counter, "counter-evidence withdrawn")
        self.f.grant(rate=ref)

    def test_unrelated_revocation_does_not_affect_permit(self):
        self.f.grant()
        self.c.change_basis("basis:unrelated-suite", "revoked", "unrelated defect")
        self.assertEqual(self.c.permit("permit-41")["status"], "authorized")
        self.assertEqual(self.c.metrics.permits_reassessed, 0)

    def test_export_does_not_contain_secrets(self):
        self.assertNotIn(CI_KEY.decode(), json.dumps(self.c.export()))

    def test_audit_is_append_only(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.f.store.transaction():
                self.c.db.execute("DELETE FROM events")

    def test_actual_local_test_gap_is_reproducible(self):
        self.assertTrue(run_limiter_test("test-suite-v3", enabled=False)["passed"])
        self.assertFalse(run_limiter_test("test-suite-v4", enabled=False)["passed"])
        self.assertTrue(run_limiter_test("test-suite-v4", enabled=True)["passed"])


class ComparativeAndPersistenceTests(unittest.TestCase):
    def test_strong_revalidation_and_graph_both_block_known_defect(self):
        for mode in Mode:
            with self.subTest(mode=mode):
                f = build_fixture(mode)
                try:
                    f.grant()
                    f.controller.change_basis("basis:test-suite-v3", "revoked", "defect")
                    if mode == Mode.A:
                        f.controller.execute("permit-41", "deploy-worker-7")
                    else:
                        with self.assertRaises(ContractError):
                            f.controller.execute("permit-41", "deploy-worker-7")
                finally:
                    f.close()

    def test_alternative_support_preserves_permit(self):
        f = build_fixture(alternative=True)
        try:
            f.grant()
            f.controller.change_basis("basis:test-suite-v3", "revoked", "one source defective")
            self.assertEqual(f.controller.permit("permit-41")["status"], "authorized")
            f.controller.execute("permit-41", "deploy-worker-7")
        finally:
            f.close()

    def test_transitive_invalidation(self):
        f = build_fixture(depth=5)
        try:
            f.grant()
            f.controller.change_basis("basis:pipeline-basis-0", "revoked", "upstream defect")
            self.assertEqual(f.controller.permit("permit-41")["status"], "revoked")
            self.assertEqual(f.controller.claim(f.rate)["validity_status"], "revoked")
        finally:
            f.close()

    def test_replay_survives_database_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contract.db"
            f = build_fixture(path=path)
            f.grant()
            with self.assertRaises(UncertainOutcome):
                f.controller.execute("permit-41", "deploy-worker-7", lose_ack=True)
            clock = f.clock
            f.close()
            s = Store(path)
            try:
                c = Controller(s, Mode.D, clock)
                self.assertTrue(c.execute("permit-41", "deploy-worker-7")["replayed"])
                self.assertEqual(c.resource(TARGET)["version"], 2)
            finally:
                s.close()

    def test_concurrent_retries_use_one_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contract.db"
            f = build_fixture(path=path)
            f.grant()
            s2 = Store(path)
            c2 = Controller(s2, Mode.D, f.clock)
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(lambda c: c.execute("permit-41", "deploy-worker-7"), [f.controller, c2]))
                self.assertEqual(sum(not r["replayed"] for r in results), 1)
                self.assertEqual(f.controller.resource(TARGET)["version"], 2)
            finally:
                s2.close()
                f.close()


if __name__ == "__main__":
    unittest.main()
