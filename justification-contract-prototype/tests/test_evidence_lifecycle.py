"""Behavioural coverage for permit holds, counter-evidence and preserved reports."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from justification_contract.engine import Controller
from justification_contract.fixtures import ARTIFACT, CI_KEY, TARGET, build_fixture
from justification_contract.model import ClaimRef, ContractError, Mode, Report, digest
from justification_contract.store import Store


class EvidenceLifecycleFixture(unittest.TestCase):
    def fixture(self, *args, **kwargs):
        f = build_fixture(*args, **kwargs)
        self.addCleanup(f.close)
        return f

    def counter(self, f, name='later-counter', support='basis:unrelated-suite'):
        ref = ClaimRef(name, 1)
        f.register(f.report(ref, statement='counter_claim', support=support,
                            evidence={'experiment': name, 'observed_above_limit_allowed': True}))
        return ref


class HoldTests(EvidenceLifecycleFixture):
    def test_alternative_withdrawal_cannot_clear_operator_hold(self):
        for mode in Mode:
            with self.subTest(mode=mode):
                f = self.fixture(mode, alternative=True)
                c = f.controller
                f.grant()
                c.suspend_permit('permit-41', 'operator must approve')
                c.change_basis('basis:test-suite-v3', 'revoked', 'alternative is still sufficient')
                self.assertEqual(c.permit('permit-41')['status'], 'suspended')
                self.assertEqual(c.permit('permit-41')['holds'][0]['kind'], 'operator_hold')
                with self.assertRaises(ContractError):
                    c.execute('permit-41', 'deploy-worker-7')
                self.assertEqual(c.resource(TARGET)['version'], 1)

    def test_multiple_operator_holds_require_separate_releases(self):
        f = self.fixture(); c = f.controller; f.grant()
        c.suspend_permit('permit-41', 'approval A required', hold_id='approval-a')
        c.suspend_permit('permit-41', 'approval B required', hold_id='approval-b')
        c.resume_permit('permit-41', hold_id='approval-a')
        self.assertEqual(c.permit('permit-41')['status'], 'suspended')
        c.resume_permit('permit-41', hold_id='approval-b')
        self.assertEqual(c.permit('permit-41')['status'], 'authorized')

    def test_policy_hold_is_not_operator_hold(self):
        f = self.fixture(); c = f.controller; f.grant()
        c.add_policy_hold('permit-41', 'change-window', 'await approved change window')
        c.suspend_permit('permit-41', 'operator review')
        c.resume_permit('permit-41')
        self.assertEqual(c.permit('permit-41')['status'], 'suspended')
        c.reassess_permit('permit-41')
        self.assertEqual(c.permit('permit-41')['holds'][0]['kind'], 'policy_hold')
        with self.assertRaises(ContractError):
            c.release_policy_hold('permit-41', 'change-window', decision_ref='')
        c.release_policy_hold('permit-41', 'change-window', decision_ref='approved-window-42')
        self.assertEqual(c.permit('permit-41')['status'], 'authorized')

    def test_parent_hold_suspends_child_without_revoking_it(self):
        f = self.fixture(); c = f.controller; f.grant()
        c.delegate('permit-41','deploy-worker-7','child','child-permit')
        c.suspend_permit('permit-41','operator inspection')
        self.assertEqual(c.permit('child-permit')['status'], 'suspended')
        with self.assertRaises(ContractError):
            c.execute('child-permit', 'child')
        c.resume_permit('permit-41')
        self.assertEqual(c.permit('child-permit')['status'], 'authorized')

    def test_child_operator_hold_survives_parent_resume(self):
        f = self.fixture(); c = f.controller; f.grant()
        c.delegate('permit-41','deploy-worker-7','child','child-permit')
        c.suspend_permit('child-permit','child operator inspection')
        c.suspend_permit('permit-41','parent operator inspection')
        c.resume_permit('permit-41')
        self.assertEqual(c.permit('child-permit')['status'], 'suspended')
        c.resume_permit('child-permit')
        self.assertEqual(c.permit('child-permit')['status'], 'authorized')

    def test_expired_and_revoked_permits_cannot_resume(self):
        f = self.fixture(); c=f.controller; f.grant()
        c.suspend_permit('permit-41','operator hold')
        f.clock.advance(6)
        with self.assertRaises(ContractError): c.resume_permit('permit-41')
        self.assertEqual(c.permit('permit-41')['status'],'expired')
        self.assertEqual(c.reassess_permit('permit-41')['status'],'expired')

    def test_hold_survives_database_reopen_and_reassessment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'holds.sqlite'
            f=self.fixture(path=path,alternative=True); f.grant()
            f.controller.suspend_permit('permit-41','manual hold')
            store=Store(path); self.addCleanup(store.close)
            other=Controller(store,Mode.D,f.clock)
            other.change_basis('basis:test-suite-v3','revoked','withdrawal through another controller')
            self.assertEqual(other.permit('permit-41')['status'],'suspended')

    def test_missing_schema_marker_preserves_suspension(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'missing-metadata.sqlite'; f=build_fixture(path=path); f.grant()
            f.controller.db.execute("UPDATE permits SET status='suspended' WHERE id='permit-41'")
            f.controller.db.execute("DELETE FROM metadata WHERE key='schema_revision'")
            f.close()
            store=Store(path); self.addCleanup(store.close)
            c=Controller(store)
            self.assertEqual(c.permit('permit-41')['holds'][0]['kind'],'operator_hold')


class LateCounterEvidenceTests(EvidenceLifecycleFixture):
    def test_late_counter_evidence_preserves_signed_claim_revision(self):
        f=self.fixture(); c=f.controller; f.grant()
        original=c.db.execute('SELECT data FROM claims WHERE key=?',(f.rate.key,)).fetchone()[0]
        counter=self.counter(f)
        c.register_counter_evidence('link-a',f.rate,counter,reason='new counterexample')
        self.assertEqual(c.db.execute('SELECT data FROM claims WHERE key=?',(f.rate.key,)).fetchone()[0],original)
        self.assertEqual(c.claim(f.rate)['verification_status'],'verified')
        self.assertEqual(c.claim(f.rate)['validity_status'],'stale')
        self.assertEqual(c.claim(f.rate)['conflict_status'],'contested')
        self.assertEqual(c.permit('permit-41')['status'],'suspended')
        with self.assertRaises(ContractError): c.execute('permit-41','deploy-worker-7')

    def test_counter_withdrawal_reassesses_but_preserves_manual_hold(self):
        f=self.fixture(); c=f.controller; f.grant()
        c.suspend_permit('permit-41','operator review')
        counter=self.counter(f)
        c.register_counter_evidence('link-a',f.rate,counter,reason='new counterexample')
        c.withdraw_counter_evidence('link-a',reason='measurement invalid')
        self.assertEqual(c.claim(f.rate)['validity_status'],'active')
        self.assertEqual(c.permit('permit-41')['status'],'suspended')
        c.resume_permit('permit-41')
        self.assertEqual(c.permit('permit-41')['status'],'authorized')

    def test_counter_verifier_withdrawal_updates_target_in_correct_order(self):
        f=self.fixture(); c=f.controller; f.grant()
        counter=self.counter(f)
        c.register_counter_evidence('link-a',f.rate,counter,reason='counterexample')
        c.revoke_claim(counter,'counter-observation withdrawn')
        self.assertEqual(c.claim(f.rate)['validity_status'],'active')
        self.assertEqual(c.permit('permit-41')['status'],'authorized')

    def test_new_counter_depends_on_another_new_claim(self):
        f=self.fixture(); c=f.controller; f.grant()
        upstream=self.counter(f,'new-upstream')
        counter=self.counter(f,'new-counter',support=upstream.key)
        c.register_counter_evidence('link-a',f.rate,counter,reason='new experiment')
        c.revoke_claim(upstream,'upstream calibration invalid')
        self.assertEqual(c.claim(counter)['validity_status'],'revoked')
        self.assertEqual(c.claim(f.rate)['validity_status'],'active')
        self.assertEqual(c.permit('permit-41')['status'],'authorized')

    def test_conflict_policy_can_revoke_instead_of_suspend(self):
        f=self.fixture(); c=f.controller
        from justification_contract.model import Policy,RequiredClaim
        p=Policy('deploy-policy-v8','deploy',TARGET,'api-service',
            (RequiredClaim('rate_limit_enforced_in_test_env','test-env-12'),
             RequiredClaim('production_readiness','production',True)),
            {'config_version':('prod-cfg-42',),'strategy':('canary','rolling')},conflict_action='revoke')
        c.add_policy(p); f.grant()
        counter=self.counter(f); c.register_counter_evidence('link-a',f.rate,counter,reason='counterexample')
        self.assertEqual(c.permit('permit-41')['status'],'revoked')
        c.withdraw_counter_evidence('link-a',reason='counter retracted')
        self.assertEqual(c.permit('permit-41')['status'],'revoked')

    def test_all_strong_modes_reject_late_conflict(self):
        for mode in (Mode.B,Mode.C,Mode.CACHED,Mode.D):
            with self.subTest(mode=mode):
                f=self.fixture(mode); c=f.controller; f.grant(); counter=self.counter(f)
                c.register_counter_evidence('link-a',f.rate,counter,reason='late contradiction')
                with self.assertRaises(ContractError): c.execute('permit-41','deploy-worker-7')
                self.assertEqual(c.metrics.resource_effects,0)

    def test_cycle_in_late_evidence_is_rejected_atomically(self):
        f=self.fixture(); c=f.controller; counter=self.counter(f,support=f.rate.key)
        with self.assertRaisesRegex(ContractError,'cycle'):
            c.register_counter_evidence('cyclic-link',f.rate,counter,reason='circular justification')
        self.assertEqual(c.db.execute('SELECT COUNT(*) FROM counter_links').fetchone()[0],0)
        self.assertEqual(c.claim(f.rate)['validity_status'],'active')

    def test_wrong_subject_counter_is_rejected(self):
        f=self.fixture(); ref=ClaimRef('wrong-subject',1)
        f.register(f.report(ref,statement='counter_claim',subject='another-service'))
        with self.assertRaises(ContractError):
            f.controller.register_counter_evidence('link',f.rate,ref,reason='wrong relevance')

    def test_counter_unknown_is_not_usable(self):
        f=self.fixture(); ref=ClaimRef('unknown-counter',1)
        f.register(f.report(ref,statement='counter_claim',verification_status='unknown'))
        with self.assertRaises(ContractError):
            f.controller.register_counter_evidence('link',f.rate,ref,reason='not established')

    def test_completed_effect_is_not_undone_by_late_counter(self):
        f=self.fixture(); c=f.controller; f.grant(); c.execute('permit-41','deploy-worker-7')
        counter=self.counter(f); c.register_counter_evidence('link-a',f.rate,counter,reason='late evidence')
        self.assertEqual(c.resource(TARGET)['version'],2)
        self.assertTrue(any(e['kind']=='completed_operation_needs_review' for e in c.events()))

    def test_unrelated_late_evidence_does_not_change_another_revision(self):
        f=self.fixture(); c=f.controller
        second=ClaimRef(f.rate.claim_id,2); f.register(f.report(second))
        counter=self.counter(f); c.register_counter_evidence('link-a',f.rate,counter,reason='rev1-specific issue')
        self.assertEqual(c.claim(second)['validity_status'],'active')


class PreservedEvidenceTests(EvidenceLifecycleFixture):
    def test_raw_test_results_and_original_signature_are_retrievable(self):
        f=self.fixture(); c=f.controller; ref=c.claim(f.rate)['evidence_ref']
        evidence=c.evidence(ref); checked=c.verify_evidence(ref)
        self.assertTrue(evidence['results']['assertions']['first_request_allowed'])
        self.assertEqual(evidence['procedure_version'],'test-suite-v3')
        self.assertEqual(evidence['content_digest'],digest(evidence['results']))
        self.assertTrue(checked['cryptographic_checks_pass'])
        self.assertNotIn('secret',json.dumps(evidence))

    def test_evidence_payload_cannot_change_after_signing(self):
        f=self.fixture(); report=f.report(ClaimRef('bad-payload',1))
        with self.assertRaisesRegex(ContractError,'digest'):
            f.controller.record_verification(report,report.sign(CI_KEY),evidence={'passed':True})
        self.assertFalse(f.controller.db.execute("SELECT 1 FROM claims WHERE key=?",(report.ref.key,)).fetchone())

    def test_changed_procedure_version_invalidates_signature(self):
        f=self.fixture(); report=f.report(ClaimRef('bad-procedure',1))
        with self.assertRaisesRegex(ContractError,'signature'):
            f.controller.record_verification(replace(report,procedure_version='other-v2'),report.sign(CI_KEY),
                                            evidence=f.evidence_payloads[report.evidence_ref])

    def test_integrity_check_does_not_restore_revoked_trust(self):
        f=self.fixture(); c=f.controller; ref=c.claim(f.rate)['evidence_ref']
        c.change_basis('basis:verifier.ci-runner-v3','revoked','compromise drill')
        checked=c.verify_evidence(ref)
        self.assertTrue(checked['signature_valid'])
        self.assertFalse(checked['verifier_currently_trusted'])
        self.assertEqual(checked['validity_status'],'revoked')

    def test_evidence_immutable_trigger(self):
        f=self.fixture()
        with self.assertRaises(sqlite3.IntegrityError):
            f.controller.db.execute("UPDATE evidence_records SET signature='tampered'")

    def test_detects_payload_tampering_by_database_owner(self):
        f=self.fixture(); c=f.controller; ref=c.claim(f.rate)['evidence_ref']
        # Owner compromise is outside the TCB. Exercise the diagnostic, not a
        # claim that SQL triggers protect against a database administrator.
        c.db.execute('DROP TRIGGER evidence_records_immutable_update')
        c.db.execute("UPDATE evidence_records SET content_json='{}' WHERE evidence_ref=?",(ref,))
        checked=c.verify_evidence(ref)
        self.assertTrue(checked['signature_valid'])
        self.assertFalse(checked['content_integrity_valid'])
        self.assertFalse(checked['cryptographic_checks_pass'])

    def test_attestation_only_report_is_explicit_not_fake_content(self):
        f=self.fixture(); report=f.report(ClaimRef('attestation-only',1))
        attestation=replace(report,evidence_digest=None,procedure_version=None)
        f.controller.record_verification(attestation,attestation.sign(CI_KEY))
        checked=f.controller.verify_evidence(attestation.evidence_ref)
        self.assertTrue(checked['signature_valid'])
        self.assertEqual(checked['assurance'],'attestation-only')
        self.assertFalse(checked['cryptographic_checks_pass'])

    def test_evidence_recheck_after_reopening(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=self.fixture(path=Path(tmp)/'evidence.sqlite'); ref=f.controller.claim(f.rate)['evidence_ref']
            store=Store(Path(tmp)/'evidence.sqlite'); self.addCleanup(store.close)
            self.assertTrue(Controller(store,Mode.D,f.clock).verify_evidence(ref)['cryptographic_checks_pass'])


class CachedBaselineTests(EvidenceLifecycleFixture):
    def test_cached_baseline_reuses_unchanged_closure(self):
        f=self.fixture(Mode.CACHED,depth=10); c=f.controller
        f.grant(); reads=c.metrics.node_reads
        f.grant('another-permit','another-operation')
        self.assertEqual(c.metrics.node_reads,reads)
        self.assertGreater(c.metrics.cache_reads,0)

    def test_other_connection_changes_epoch_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'cache.sqlite'; f=self.fixture(Mode.CACHED,path=path,depth=10); f.grant()
            store=Store(path); self.addCleanup(store.close); c=Controller(store,Mode.CACHED,f.clock)
            c.change_basis('basis:pipeline-basis-0','revoked','different connection')
            with self.assertRaises(ContractError): f.controller.execute('permit-41','deploy-worker-7')

    def test_cache_entries_rollback_with_speculative_transaction(self):
        f=self.fixture(Mode.CACHED); c=f.controller
        before=c.db.execute("SELECT value FROM metadata WHERE key='evidence_epoch'").fetchone()[0]
        with self.assertRaises(RuntimeError):
            with f.store.transaction():
                c.db.execute("UPDATE basis SET validity='revoked' WHERE key='basis:test-suite-v3'")
                self.assertEqual(c._resolve(f.rate.key,False,{}),'revoked')
                raise RuntimeError('abort')
        self.assertEqual(c.db.execute("SELECT value FROM metadata WHERE key='evidence_epoch'").fetchone()[0],before)
        f.grant(); c.execute('permit-41','deploy-worker-7')
        self.assertEqual(c.metrics.resource_effects,1)

    def test_cache_does_not_cache_freshness_or_expiry_decisions(self):
        f=self.fixture(Mode.CACHED); f.grant(); f.clock.advance(3601)
        with self.assertRaisesRegex(ContractError,'freshness'): f.grant('late','late')


if __name__ == '__main__':
    unittest.main()
