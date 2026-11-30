"""Local CI and resource fixtures. These do not execute a real deployment."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .engine import Controller
from .model import ClaimRef, ManualClock, Mode, Policy, Report, RequiredClaim, digest
from .store import Store

# Public test-only secrets. Never use them for a real verifier or API.
CI_KEY = b"public-demonstration-ci-key-only"
OBSERVER_KEY = b"public-demonstration-observer-key"
ARTIFACT = digest({"service": "api-service", "version": "commit-a", "rate_limit": 2})
OTHER_ARTIFACT = digest({"service": "api-service", "version": "commit-b", "rate_limit": 3})
TARGET = "production/api-service"
PARAMETERS = {"config_version": "prod-cfg-42", "strategy": "canary"}


class RateLimiter:
    def __init__(self, enabled: bool = True, limit: int = 2) -> None:
        self.enabled, self.limit, self.requests = enabled, limit, 0

    def allow(self) -> bool:
        self.requests += 1
        return not self.enabled or self.requests <= self.limit


def run_limiter_test(suite: str, *, enabled: bool) -> dict[str, Any]:
    limiter = RateLimiter(enabled)
    if suite == "test-suite-v3":
        results = {"first_request_allowed": limiter.allow() is True}
    elif suite == "test-suite-v4":
        observed = [limiter.allow() for _ in range(3)]
        results = {"within_limit_allowed": observed[:2] == [True, True],
                   "above_limit_denied": observed[2] is False}
    else:
        raise ValueError("Unknown local test suite")
    return {"suite": suite, "enabled": enabled, "assertions": results, "passed": all(results.values())}


@dataclass
class Fixture:
    store: Store
    controller: Controller
    clock: ManualClock
    rate: ClaimRef
    readiness: ClaimRef
    extra_support: str | None = None
    evidence_payloads: dict[str, Any] = field(default_factory=dict)

    def grant(self, permit_id: str = "permit-41", operation_id: str = "deploy-41",
              rate: ClaimRef | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.controller.authorise(
            permit_id=permit_id, executor_id="deploy-worker-7", operation_id=operation_id,
            action="deploy", target=TARGET, artifact_digest=ARTIFACT,
            parameters=PARAMETERS, claims=(rate or self.rate, self.readiness), **kwargs,
        )

    def report(self, ref: ClaimRef, *, suite: str = "test-suite-v3", statement: str = "rate_limit_enforced_in_test_env",
               support: Any = None, **overrides: Any) -> Report:
        fields: dict[str, Any] = {
            "ref": ref, "statement": statement, "subject": "api-service",
            "artifact_digest": ARTIFACT, "environment": "test-env-12", "config_version": "test-cfg-1",
            "verification_status": "verified", "evidence_ref": f"run-{ref.claim_id}-{ref.revision}",
            "verification_time": self.clock.now(), "verifier_version": "ci-runner-v3",
            "support": support or {"all_of": ["basis:" + suite, "basis:test-env-12"]},
        }
        evidence = overrides.pop("evidence", None)
        if evidence is None:
            if statement == "rate_limit_enforced_in_test_env":
                evidence = run_limiter_test(suite, enabled=True)
            else:
                evidence = {"kind": "synthetic-fixture-observation", "statement": statement,
                            "environment": overrides.get("environment", fields["environment"]),
                            "config_version": overrides.get("config_version", fields["config_version"])}
        fields["procedure_version"] = suite if statement == "rate_limit_enforced_in_test_env" else "fixture-observer-v1"
        fields["evidence_digest"] = digest(evidence)
        fields.update(overrides)
        self.evidence_payloads[fields["evidence_ref"]] = evidence
        return Report(**fields)

    def register(self, report: Report, key: bytes = CI_KEY) -> ClaimRef:
        return self.controller.record_verification(report, report.sign(key),
                    evidence=self.evidence_payloads.get(report.evidence_ref))

    def close(self) -> None:
        self.store.close()


def build_fixture(mode: Mode = Mode.D, path: str | Path = ":memory:", *, depth: int = 0,
                  alternative: bool = False) -> Fixture:
    if depth < 0 or depth > 100:
        raise ValueError("depth must be between 0 and 100")
    store = Store(path)
    clock = ManualClock()
    controller = Controller(store, mode, clock)
    for name in ("test-suite-v3", "test-env-12", "production-config-42", "resource-observer", "unrelated-suite"):
        controller.add_basis(name)
    controller.add_verifier("ci-runner-v3", CI_KEY,
                            ("rate_limit_enforced_in_test_env", "production_readiness", "pipeline_step", "counter_claim"))
    controller.add_verifier("resource-observer-v1", OBSERVER_KEY, ("deployed_artifact_matches_request",))
    rate, readiness = ClaimRef("claim-184", 1), ClaimRef("prod-readiness-42", 1)
    fixture = Fixture(store, controller, clock, rate, readiness)
    previous: str | None = None
    for i in range(depth):
        name = f"pipeline-basis-{i}"
        controller.add_basis(name)
        support = {"all_of": ["basis:" + name] + ([previous] if previous else [])}
        ref = ClaimRef(f"pipeline-{i}", 1)
        fixture.register(fixture.report(ref, statement="pipeline_step", support=support))
        previous = ref.key
    fixture.extra_support = previous
    suite: Any = "basis:test-suite-v3"
    if alternative:
        controller.add_basis("test-suite-alternative")
        suite = {"any_of": [suite, "basis:test-suite-alternative"]}
    support = {"all_of": [suite, "basis:test-env-12"] + ([previous] if previous else [])}
    # Real, tiny fixture tests are executed; a signed report is the verifier's attestation.
    assert run_limiter_test("test-suite-v3", enabled=True)["passed"]
    fixture.register(fixture.report(rate, support=support))
    fixture.register(fixture.report(readiness, statement="production_readiness",
                                   environment="production", config_version="prod-cfg-42",
                                   support="basis:production-config-42"))
    policy = Policy(
        version="deploy-policy-v7", action="deploy", target=TARGET, subject="api-service",
        requirements=(RequiredClaim("rate_limit_enforced_in_test_env", "test-env-12"),
                      RequiredClaim("production_readiness", "production", True)),
        allowed_parameters={"config_version": ("prod-cfg-42",), "strategy": ("canary", "rolling")},
    )
    controller.add_policy(policy)
    controller.grant_acl("deploy-worker-7", "deploy", TARGET)
    controller.add_resource(TARGET, "prod-cfg-42")
    return fixture


def observe_outcome(fixture: Fixture, permit_id: str, *, claim_id: str = "outcome-42") -> ClaimRef:
    c = fixture.controller
    receipt = c.reconcile(permit_id, "deploy-worker-7")
    resource = c.resource(TARGET)
    passed = (receipt.get("artifact_digest") == resource["artifact_digest"]
              and receipt.get("resource_version") == resource["version"])
    report = Report(
        ref=ClaimRef(claim_id, 1), statement="deployed_artifact_matches_request", subject="api-service",
        artifact_digest=ARTIFACT, environment="production", config_version=resource["config_version"],
        verification_status="verified" if passed else "unknown", evidence_ref="observation-" + claim_id,
        verification_time=fixture.clock.now(), verifier_version="resource-observer-v1",
        support="basis:resource-observer", operation_id=receipt["operation_id"],
        evidence_digest=digest({"receipt": receipt, "observed_resource": resource}),
        procedure_version="resource-observation-v1",
    )
    return c.record_verification(report, report.sign(OBSERVER_KEY),
                                 evidence={"receipt": receipt, "observed_resource": resource})
