"""Demonstrates independent holds, late counter-evidence and preserved reports."""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any
from .fixtures import build_fixture
from .model import ClaimRef, ContractError


def run_lifecycle_demo(output: Path) -> dict[str, Any]:
    f=build_fixture(alternative=True);c=f.controller
    stages=[]
    def snapshot(label: str) -> None:
        stages.append({'stage':label,'claim':c.claim(f.rate),'permit':c.permit('permit-41')})
    try:
        f.grant();snapshot('issued')
        c.suspend_permit('permit-41','operator must inspect the incident');snapshot('operator_hold')
        c.change_basis('basis:test-suite-v3','revoked','one OR alternative was withdrawn')
        snapshot('automatic_reassessment_did_not_clear_operator_hold')
        try:
            c.execute('permit-41','deploy-worker-7')
            raise AssertionError('Operator hold was bypassed')
        except ContractError:
            pass
        c.resume_permit('permit-41');snapshot('explicit_operator_release')
        counter=ClaimRef('independent-counterexperiment',1)
        f.register(f.report(counter,statement='counter_claim',support='basis:unrelated-suite',
            evidence={'fixture':'simulated independent observation','rate_limit_violated':True}))
        c.register_counter_evidence('counter-link-1',f.rate,counter,reason='new result challenges the prior assertion')
        snapshot('late_counter_evidence_suspends_existing_permit')
        c.add_policy_hold('permit-41','incident-assessment','policy requires incident assessment before resuming')
        c.withdraw_counter_evidence('counter-link-1',reason='counterexperiment calibration was invalid')
        snapshot('counter_retraction_does_not_clear_policy_hold')
        c.release_policy_hold('permit-41','incident-assessment',decision_ref='operator-approved-incident-42')
        snapshot('all_holds_cleared')
        evidence_ref=c.claim(f.rate)['evidence_ref']
        result={'stages':stages,'evidence':c.evidence(evidence_ref),'recheck':c.verify_evidence(evidence_ref),
                'resource_effects':c.metrics.resource_effects,'scope':'Deterministic local demonstration; no live LLM.'}
        output.mkdir(parents=True,exist_ok=True)
        (output/'lifecycle-demo.json').write_text(json.dumps(result,indent=2)+'\n')
        (output/'audit.json').write_text(json.dumps(c.export(),indent=2)+'\n')
        for stage in stages:
            print(stage['stage'], '=>',stage['permit']['status'],[h['kind'] for h in stage['permit']['holds']])
        print('Evidence:',json.dumps(result['recheck']))
        return result
    finally:
        f.close()
