"""The article's running example, with actual local executions and a saved audit."""
from __future__ import annotations
import json
from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Any

from .fixtures import build_fixture, observe_outcome, run_limiter_test
from .model import ClaimRef, ContractError, UncertainOutcome


def run_demo(output: Path) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    db_path = output / "demo.sqlite"
    if db_path.exists():
        raise ContractError(f"{db_path} already exists; choose another output directory")
    f = build_fixture()
    c = f.controller
    stages: list[dict[str, Any]] = []
    def stage(name: str, **details: Any) -> None:
        stages.append({"stage": name, **details})
        print(f"\n{name}")
        for key, value in details.items():
            print(f"  {key}: {json.dumps(value, ensure_ascii=False)}")
    try:
        fake = f.report(ClaimRef("model-says-verified", 1))
        try:
            c.record_verification(fake, "0" * 64)
        except ContractError as exc:
            stage("1. A model cannot write verified into the trusted registry", decision="BLOCKED", reason=str(exc))
        permit = f.grant()
        (output / "initial_claim.json").write_text(json.dumps(c.claim(f.rate), indent=2) + "\n")
        (output / "initial_permit.json").write_text(json.dumps(permit, indent=2) + "\n")
        stage("2. A permit binds exact claim revisions", permit="permit-41", status=permit["status"],
              claim_revision=permit["requires"][0])
        gap = {"defective_test_on_disabled_limiter": run_limiter_test("test-suite-v3", enabled=False),
               "corrected_test_on_disabled_limiter": run_limiter_test("test-suite-v4", enabled=False)}
        stage("3. The procedure itself is defective", **gap)
        f.clock.advance(1)
        c.change_basis("basis:test-suite-v3", "revoked", "Test did not exercise requests above the rate limit")
        claim = c.claim(f.rate)
        stage("4. Invalidate grounds, preserving the historical result",
              verification_status=claim["verification_status"], validity_status=claim["validity_status"],
              old_permit_status=c.permit("permit-41")["status"])
        try:
            c.execute("permit-41", "deploy-worker-7")
        except ContractError as exc:
            stage("5. The withdrawn permit cannot execute", decision="BLOCKED", reason=str(exc))
        c.add_basis("test-suite-v4")
        assert run_limiter_test("test-suite-v4", enabled=True)["passed"]
        new_ref = ClaimRef("claim-184", 2)
        f.register(f.report(new_ref, suite="test-suite-v4"))
        stage("6. Reverification creates revision 2; revision 1's permit stays revoked",
              new_claim=c.claim(new_ref)["revision"], old_permit_status=c.permit("permit-41")["status"])
        f.grant("permit-42", "deploy-42", new_ref)
        try:
            c.execute("permit-42", "deploy-worker-7", lose_ack=True)
        except UncertainOutcome as exc:
            stage("7. The resource commits, but its response is lost", client_outcome="unknown", reason=str(exc))
        receipt = c.reconcile("permit-42", "deploy-worker-7")
        replay = c.execute("permit-42", "deploy-worker-7")
        stage("8. Reconcile and safely replay the same logical operation",
              receipt=receipt, replayed=replay["replayed"], resource_effects=c.metrics.resource_effects)
        outcome_ref = observe_outcome(f, "permit-42")
        stage("9. Outcome verification is a separate claim",
              claim_id=outcome_ref.claim_id, statement=c.claim(outcome_ref)["statement"],
              verification_status=c.claim(outcome_ref)["verification_status"])
        c.change_basis("basis:test-suite-v4", "revoked", "Post-execution withdrawal drill")
        stage("10. Revocation cannot undo an effect already committed",
              permit_status=c.permit("permit-42")["status"],
              review_events=sum(e["kind"] == "completed_operation_needs_review" for e in c.events()),
              resource_effects=c.metrics.resource_effects)
        export = c.export()
        (output / "audit.json").write_text(json.dumps(export, indent=2) + "\n")
        (output / "demo.json").write_text(json.dumps({"scope": "local SQLite demonstration", "stages": stages}, indent=2) + "\n")
        lines = ["digraph justification_contract {", '  rankdir="LR";']
        for edge in export["edges"]:
            lines.append(f'  {json.dumps(edge["upstream"])} -> {json.dumps(edge["downstream"])};')
        lines.append("}")
        (output / "dependencies.dot").write_text("\n".join(lines) + "\n")
        with closing(sqlite3.connect(db_path)) as destination:
            f.store.db.backup(destination)
        print(f"\nSaved demo stages, audit, dependency graph and local database to {output}")
        return export
    finally:
        f.close()
