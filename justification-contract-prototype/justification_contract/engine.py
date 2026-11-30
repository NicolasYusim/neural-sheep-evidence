"""Reference controller and a transactional, simulated deployment resource.

All atomicity guarantees are LOCAL to one SQLite database. There is deliberately
no claim of atomic authorisation across an external API or a distributed system.
"""
from __future__ import annotations

import heapq
import hmac
import json
import sqlite3
import time
from typing import Any

from .model import (
    ClaimRef, ContractError, EvidenceConflict, ManualClock, Metrics, Mode, Policy, RealClock, Report,
    UncertainOutcome, Validity, Verification, artifact, canonical, digest,
    expression_refs, finite_number, identifier,
)
from .store import Store


class Controller:
    def __init__(self, store: Store, mode: Mode = Mode.D, clock: Any = None) -> None:
        self.store = store
        self.db = store.db
        self.mode = Mode(mode)
        self.clock = clock or RealClock()
        self.metrics = Metrics()
        with store.transaction():
            row = self.db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
            if row and row[0] != self.mode.value:
                raise ContractError("A database cannot switch baseline mode")
            self.db.execute("INSERT OR IGNORE INTO metadata VALUES('mode',?)", (self.mode.value,))
            self.db.execute("INSERT OR IGNORE INTO metadata VALUES('registry_available','true')")

    def _event(self, kind: str, entity: str, data: Any) -> None:
        self.db.execute("INSERT INTO events(occurred_at,kind,entity,data) VALUES(?,?,?,?)",
                        (self.clock.now(), kind, entity, canonical(data)))
        self.metrics.audit_events += 1

    def _online(self) -> bool:
        return self.db.execute("SELECT value FROM metadata WHERE key='registry_available'").fetchone()[0] == "true"

    def _require_online(self) -> None:
        if not self._online():
            raise ContractError("Evidence registry unavailable: fail closed")

    def set_registry_available(self, available: bool) -> None:
        """Fault-injection hook, NOT an agent capability."""
        with self.store.transaction():
            self.db.execute("UPDATE metadata SET value=? WHERE key='registry_available'",
                            ("true" if available else "false",))
            self._event("registry_availability", "registry", {"available": available})

    def _node_exists(self, key: str) -> bool:
        if key.startswith("basis:"):
            return self.db.execute("SELECT 1 FROM basis WHERE key=?", (key,)).fetchone() is not None
        return self.db.execute("SELECT 1 FROM claims WHERE key=?", (key,)).fetchone() is not None

    def _edge(self, upstream: str, downstream: str) -> None:
        if self.mode == Mode.D:
            cur = self.db.execute("INSERT OR IGNORE INTO edges VALUES(?,?)", (upstream, downstream))
            self.metrics.edge_writes += cur.rowcount

    def add_basis(self, name: str, kind: str = "procedure", description: str = "") -> str:
        key = "basis:" + identifier(name)
        with self.store.transaction():
            self.db.execute("INSERT INTO basis VALUES(?,?,?,?,?)",
                            (key, kind, "active", description, self.clock.now()))
            self._event("basis_registered", key, {"kind": kind})
        return key

    def add_verifier(self, version: str, secret: bytes, statements: tuple[str, ...]) -> None:
        """Trusted operator configuration. Demo HMAC keys are not production PKI."""
        identifier(version)
        if not isinstance(secret, bytes) or len(secret) < 16 or not statements:
            raise ContractError("Verifier requires a key of at least 16 bytes and an explicit scope")
        key = "basis:verifier." + version
        with self.store.transaction():
            self.db.execute("INSERT INTO basis VALUES(?,?,?,?,?)",
                            (key, "verifier", "active", version, self.clock.now()))
            self.db.execute("INSERT INTO verifiers VALUES(?,?,?,?)",
                            (version, secret, canonical(list(statements)), key))
            self._event("verifier_registered", key, {"statements": statements})

    def _claim_data(self, key: str) -> dict[str, Any]:
        row = self.db.execute("SELECT data FROM claims WHERE key=?", (key,)).fetchone()
        if not row:
            raise ContractError(f"Unknown exact claim revision: {key}")
        return json.loads(row[0])

    def _check_revision(self, ref: ClaimRef) -> None:
        latest = self.db.execute("SELECT MAX(revision) FROM claims WHERE claim_id=?", (ref.claim_id,)).fetchone()[0]
        if ref.revision != (latest or 0) + 1:
            raise ContractError("New verification must create the next immutable revision")

    def propose(self, ref: ClaimRef, statement: str, subject: str, artifact_digest: str) -> None:
        """An agent can propose; there is no caller-controlled verified status."""
        artifact(artifact_digest)
        data = {**ref.to_dict(), "statement": statement, "subject": subject,
                "artifact_digest": artifact_digest, "verification_status": "proposed",
                "verification_time": self.clock.now(), "support": None, "contradicts": []}
        with self.store.transaction():
            self._check_revision(ref)
            self.db.execute("INSERT INTO claims VALUES(?,?,?,?,NULL)",
                            (ref.key, ref.claim_id, ref.revision, canonical(data)))
            self.db.execute("INSERT INTO claim_validity VALUES(?,?,?,?,?)",
                            (ref.key, "active", "active", "proposal only", self.clock.now()))
            self._event("claim_proposed", ref.key, data)

    def record_verification(self, report: Report, signature: str, *, evidence: Any = None) -> ClaimRef:
        # Freeze all caller-owned mutable dictionaries before checking the signature.
        data = json.loads(canonical(report.to_dict()))
        artifact(data["artifact_digest"])
        signed_data = canonical(data)
        evidence_json = canonical(evidence) if evidence is not None else None
        evidence_hash = digest(evidence) if evidence is not None else None
        if data.get("evidence_digest") is not None:
            artifact(data["evidence_digest"])
            if not data.get("procedure_version"):
                raise ContractError("Content-bound evidence requires a procedure version")
        elif evidence is not None:
            raise ContractError("Evidence content must be covered by the signed report digest")
        if data.get("procedure_version") is not None:
            identifier(data["procedure_version"])
        if not isinstance(signature, str):
            raise ContractError("Signature must be a hexadecimal string")
        identifier(data["evidence_ref"])
        try:
            status = Verification(data["verification_status"])
        except ValueError as exc:
            raise ContractError("Unknown verification status") from exc
        if status == Verification.PROPOSED:
            raise ContractError("Use propose() for unverified proposals")
        finite_number(data["verification_time"], "verification_time")
        if data["verification_time"] > self.clock.now():
            raise ContractError("Verification cannot be from the future")
        refs = expression_refs(data["support"])
        for ref in data["contradicts"]:
            refs.update(expression_refs(ref))
        with self.store.transaction():
            self._require_online()
            verifier = self.db.execute("SELECT * FROM verifiers WHERE version=?",
                                       (data["verifier_version"],)).fetchone()
            if not verifier:
                raise ContractError("Untrusted verifier")
            expected = hmac.new(bytes(verifier["secret"]), canonical(data).encode(), "sha256").hexdigest()
            if not hmac.compare_digest(expected, signature):
                raise ContractError("Invalid verifier signature")
            if data.get("evidence_digest") is not None and (evidence_json is None or data["evidence_digest"] != evidence_hash):
                raise ContractError("Evidence payload missing or digest mismatch")
            if data["statement"] not in json.loads(verifier["statements"]):
                raise ContractError("Verifier is outside its statement scope")
            if self._resolve(verifier["basis_key"], False, {}) != "active":
                raise ContractError("Verifier trust withdrawn or stale")
            self._check_revision(report.ref)
            for key in refs:
                if not self._node_exists(key):
                    raise ContractError(f"Missing dependency {key}; forward references are forbidden")
            # References can only point to existing nodes, so new claims cannot form a cycle.
            data["verifier_basis"] = verifier["basis_key"]
            self.db.execute("INSERT INTO claims VALUES(?,?,?,?,?)",
                            (report.ref.key, report.ref.claim_id, report.ref.revision,
                             canonical(data), report.evidence_ref))
            self.db.execute("INSERT INTO evidence_records VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (data["evidence_ref"], report.ref.key, signed_data, signature,
                             "HMAC-SHA256", evidence_json, evidence_hash,
                             data.get("procedure_version", data["verifier_version"]),
                             int(evidence_json is not None), self.clock.now()))
            self.db.execute("INSERT INTO claim_validity VALUES(?,?,?,?,?)",
                            (report.ref.key, "active", "active", "registered", self.clock.now()))
            for key in refs | {verifier["basis_key"]}:
                self._edge(key, report.ref.key)
            state = self._resolve(report.ref.key, False, {})
            self.db.execute("UPDATE claim_validity SET effective_status=? WHERE key=?", (state, report.ref.key))
            self._event("verification_recorded", report.ref.key, data)
        return report.ref

    @staticmethod
    def _all(states: list[str]) -> str:
        if all(s == "active" for s in states):
            return "active"
        if "revoked" in states:
            return "revoked"
        return "conflicted" if "conflicted" in states else "stale"

    def _expr(self, expr: Any, cached: bool, memo: dict[str, str]) -> str:
        if isinstance(expr, str):
            return self._resolve(expr, cached, memo)
        op, children = next(iter(expr.items()))
        states = [self._expr(child, cached, memo) for child in children]
        if op == "all_of":
            return self._all(states)
        if "active" in states:
            return "active"
        if all(s == "revoked" for s in states):
            return "revoked"
        return "conflicted" if "conflicted" in states else "stale"

    def _resolve(self, key: str, cached: bool, memo: dict[str, str]) -> str:
        if key in memo:
            return memo[key]
        epoch = None
        if self.mode == Mode.CACHED:
            # A single transactional generation covers *all* evidence mutations.
            # Cached rows roll back with speculative writes. No stale per-process cache.
            self.metrics.epoch_reads += 1
            epoch = int(self.db.execute("SELECT value FROM metadata WHERE key='evidence_epoch'").fetchone()[0])
            self.metrics.cache_reads += 1
            hit = self.db.execute("SELECT state FROM resolution_cache WHERE key=? AND epoch=?", (key, epoch)).fetchone()
            if hit:
                memo[key] = hit[0]
                return hit[0]
        self.metrics.node_reads += 1
        if key.startswith("basis:"):
            row = self.db.execute("SELECT validity FROM basis WHERE key=?", (key,)).fetchone()
            if not row:
                raise ContractError(f"Unknown basis {key}")
            state = row[0]
        else:
            data = self._claim_data(key)
            row = self.db.execute("SELECT * FROM claim_validity WHERE key=?", (key,)).fetchone()
            if row["own_status"] != "active":
                state = row["own_status"]
            elif data["verification_status"] != "verified":
                state = "stale"  # insufficient for use; public verification status stays distinct
            elif cached:
                state = row["effective_status"]
            else:
                state = self._all([
                    self._resolve(data["verifier_basis"], cached, memo),
                    self._expr(data["support"], cached, memo),
                ])
                # A counter-claim must itself be currently verified and applicable.
                if state != "revoked" and any(self._resolve(c, cached, memo) == "active"
                        for c in self._counter_refs(key, data)):
                    state = "conflicted"
        memo[key] = state
        if epoch is not None:
            self.db.execute("INSERT OR REPLACE INTO resolution_cache VALUES(?,?,?)", (key, epoch, state))
            self.metrics.cache_writes += 1
        return state

    def _claim_view(self, key: str) -> dict[str, Any]:
        data = self._claim_data(key)
        # Applicability is separate from sufficiency for authorisation.
        if data["verification_status"] != "verified":
            data["validity_status"] = self.db.execute(
                "SELECT own_status FROM claim_validity WHERE key=?", (key,)).fetchone()[0]
        else:
            state = self._resolve(key, self.mode == Mode.D, {})
            data["validity_status"] = "stale" if state == "conflicted" else state
            if state == "conflicted":
                data["conflict_status"] = "contested"
        return data

    def claim(self, ref: ClaimRef) -> dict[str, Any]:
        with self.store.transaction():
            return self._claim_view(ref.key)

    def _counter_refs(self, key: str, data: dict[str, Any]) -> set[str]:
        refs = set(data.get("contradicts", []))
        refs.update(r[0] for r in self.db.execute(
            "SELECT l.counter_key FROM counter_links l JOIN counter_link_status s ON l.id=s.id "
            "WHERE l.target_key=? AND s.active=1", (key,)))
        return refs

    def _historical_upstreams(self, key: str) -> set[str]:
        if key.startswith("basis:"):
            return set()
        data = self._claim_data(key)
        refs = expression_refs(data["support"]) if data.get("support") else set()
        refs.update(data.get("contradicts", []))
        refs.update(r[0] for r in self.db.execute("SELECT counter_key FROM counter_links WHERE target_key=?", (key,)))
        if data.get("verifier_basis"):
            refs.add(data["verifier_basis"])
        return refs

    def register_counter_evidence(self, link_id: str, target: ClaimRef, counter: ClaimRef, *, reason: str) -> None:
        """Trusted operator asserts relevance; this API does not infer semantic contradiction.

        Both reports remain immutable. A separate, auditable link changes applicability.
        Cycles (including through historical links) are rejected, rather than guessed at.
        """
        identifier(link_id)
        if not reason:
            raise ContractError("Counter-evidence needs an explicit relevance reason")
        with self.store.transaction():
            self._require_online()
            t, c = self._claim_data(target.key), self._claim_data(counter.key)
            if (t["subject"], t["artifact_digest"]) != (c["subject"], c["artifact_digest"]):
                raise ContractError("Counter-evidence must concern the same subject and artefact")
            if self._resolve(counter.key, False, {}) != "active" or c["verification_status"] != "verified":
                raise ContractError("Counter-evidence must have active verified grounds")
            seen: set[str] = set()
            pending = [counter.key]
            while pending:
                node = pending.pop()
                if node == target.key:
                    raise ContractError("Counter-evidence would create a dependency cycle")
                if node not in seen:
                    seen.add(node)
                    pending.extend(self._historical_upstreams(node))
            self.db.execute("INSERT INTO counter_links VALUES(?,?,?,?,?)",
                            (link_id, target.key, counter.key, reason, self.clock.now()))
            self.db.execute("INSERT INTO counter_link_status VALUES(?,?,?,?)",
                            (link_id, 1, reason, self.clock.now()))
            self._edge(counter.key, target.key)
            self._event("counter_evidence_registered", target.key,
                        {"link_id": link_id, "counter": counter.to_dict(), "reason": reason})
            self._propagate(target.key, reason, include_self=True)

    def withdraw_counter_evidence(self, link_id: str, *, reason: str) -> None:
        if not reason:
            raise ContractError("Withdrawal needs a reason")
        with self.store.transaction():
            row = self.db.execute("SELECT target_key FROM counter_links WHERE id=?", (link_id,)).fetchone()
            if not row:
                raise ContractError("Unknown counter-evidence link")
            self.db.execute("UPDATE counter_link_status SET active=0,reason=?,changed_at=? WHERE id=?",
                            (reason, self.clock.now(), link_id))
            self._event("counter_evidence_withdrawn", row[0], {"link_id": link_id, "reason": reason})
            self._propagate(row[0], reason, include_self=True)

    def evidence(self, evidence_ref: str) -> dict[str, Any]:
        """Retrieve the original signed envelope and raw results, never verifier secrets."""
        with self.store.transaction():
            row = self.db.execute("SELECT * FROM evidence_records WHERE evidence_ref=?", (evidence_ref,)).fetchone()
            if not row:
                raise ContractError("No preserved evidence envelope for this reference")
            return {"evidence_ref": row["evidence_ref"], "claim_key": row["claim_key"],
                    "signed_report": json.loads(row["report_json"]), "signature": row["signature"],
                    "algorithm": row["algorithm"], "content_digest": row["content_digest"],
                    "procedure_version": row["procedure_version"], "content_bound": bool(row["content_bound"]),
                    "results": json.loads(row["content_json"]) if row["content_json"] is not None else None}

    def verify_evidence(self, evidence_ref: str) -> dict[str, Any]:
        """Recheck authenticity and integrity. Does not re-verify semantics or restore validity."""
        with self.store.transaction():
            self.metrics.evidence_checks += 1
            row = self.db.execute("SELECT * FROM evidence_records WHERE evidence_ref=?", (evidence_ref,)).fetchone()
            if not row:
                raise ContractError("No preserved evidence envelope for this reference")
            report = json.loads(row["report_json"])
            verifier = self.db.execute("SELECT * FROM verifiers WHERE version=?", (report["verifier_version"],)).fetchone()
            signature_ok = bool(verifier) and row["algorithm"] == "HMAC-SHA256" and hmac.compare_digest(
                hmac.new(bytes(verifier["secret"]), canonical(report).encode(), "sha256").hexdigest(), row["signature"])
            payload_hash = digest(json.loads(row["content_json"])) if row["content_json"] is not None else None
            bound = bool(row["content_bound"]) and report.get("evidence_digest") is not None
            integrity_ok = bool(bound and payload_hash == row["content_digest"] == report.get("evidence_digest"))
            claim = self._claim_data(row["claim_key"])
            claim.pop("verifier_basis", None)
            binding_ok = (claim == report and report["evidence_ref"] == evidence_ref and
                          row["procedure_version"] == report.get("procedure_version", report["verifier_version"]))
            trusted = bool(verifier and self._resolve(verifier["basis_key"], False, {}) == "active")
            return {"evidence_ref": evidence_ref, "signature_valid": bool(signature_ok),
                    "content_integrity_valid": integrity_ok, "content_bound_by_signature": bound,
                    "claim_binding_valid": binding_ok, "verifier_currently_trusted": trusted,
                    "validity_status": self._claim_view(row["claim_key"])["validity_status"],
                    "assurance": "content-bound" if bound else "attestation-only",
                    "cryptographic_checks_pass": bool(signature_ok and binding_ok and integrity_ok)}

    def add_policy(self, policy: Policy, *, activate: bool = True) -> None:
        identifier(policy.version)
        if policy.conflict_action not in ("suspend", "revoke"):
            raise ContractError("Policy conflict_action must be suspend or revoke")
        if policy.action != "deploy":
            raise ContractError("This resource adapter implements deploy only")
        if not policy.requirements or len({r.statement for r in policy.requirements}) != len(policy.requirements):
            raise ContractError("Policy needs distinct mandatory claim statements")
        for name in ("max_evidence_age", "short_ttl", "long_ttl"):
            if finite_number(getattr(policy, name), name) <= 0:
                raise ContractError(f"{name} must be positive")
        if not policy.allowed_parameters or any(not v for v in policy.allowed_parameters.values()):
            raise ContractError("Policy parameter constraints must be explicit")
        with self.store.transaction():
            self.db.execute("INSERT INTO policies VALUES(?,?)", (policy.version, canonical(policy.to_dict())))
            key = "basis:policy." + policy.version
            self.db.execute("INSERT INTO basis VALUES(?,?,?,?,?)",
                            (key, "policy", "active", policy.version, self.clock.now()))
            if activate:
                old = self.db.execute("SELECT version FROM policy_bindings WHERE action=? AND target=?",
                                      (policy.action, policy.target)).fetchone()
                self.db.execute("INSERT OR REPLACE INTO policy_bindings VALUES(?,?,?)",
                                (policy.action, policy.target, policy.version))
                if old:
                    self._set_basis("basis:policy." + old[0], "revoked", "policy superseded")
            self._event("policy_registered", key, policy.to_dict())

    def grant_acl(self, executor: str, action: str, target: str) -> None:
        identifier(executor)
        with self.store.transaction():
            self.db.execute("INSERT OR IGNORE INTO acl VALUES(?,?,?)", (executor, action, target))
            self._event("acl_granted", executor, {"action": action, "target": target})

    def remove_acl(self, executor: str, action: str, target: str) -> None:
        with self.store.transaction():
            self.db.execute("DELETE FROM acl WHERE executor=? AND action=? AND target=?", (executor, action, target))
            self._event("acl_removed", executor, {"action": action, "target": target})
            # ACL is rechecked for every mode at the execution boundary.
            if self.mode == Mode.D:
                for row in self.db.execute("SELECT id,data,status FROM permits").fetchall():
                    data = json.loads(row["data"])
                    if (data["authority_owner"], data["action"], data["target"]) == (executor, action, target):
                        if row["status"] in ("authorized", "suspended"):
                            self._permit_status(row["id"], "revoked", "ACL revoked")

    def add_resource(self, target: str, config_version: str) -> None:
        with self.store.transaction():
            self.db.execute("INSERT INTO resources VALUES(?,?,?)",
                            (target, 1, canonical({"artifact_digest": None, "config_version": config_version})))

    def external_change(self, target: str, config_version: str) -> None:
        """Trusted test hook representing an independent resource change."""
        with self.store.transaction():
            row = self.db.execute("SELECT * FROM resources WHERE target=?", (target,)).fetchone()
            if not row:
                raise ContractError("Unknown resource")
            data = json.loads(row["data"])
            data["config_version"] = config_version
            self.db.execute("UPDATE resources SET version=version+1,data=? WHERE target=?", (canonical(data), target))
            self._event("external_resource_change", target, data)

    def resource(self, target: str) -> dict[str, Any]:
        with self.store.transaction():
            row = self.db.execute("SELECT * FROM resources WHERE target=?", (target,)).fetchone()
            if not row:
                raise ContractError("Unknown resource")
            return {"target": target, "version": row["version"], **json.loads(row["data"])}

    def _policy(self, version: str) -> dict[str, Any]:
        row = self.db.execute("SELECT data FROM policies WHERE version=?", (version,)).fetchone()
        if not row:
            raise ContractError("Unknown policy version")
        return json.loads(row[0])

    def _metadata_checks(self, grant: dict[str, Any], *, check_resource: bool) -> None:
        self.metrics.checks += 1
        if not self.db.execute("SELECT 1 FROM acl WHERE executor=? AND action=? AND target=?",
                               (grant["authority_owner"], grant["action"], grant["target"])).fetchone():
            raise ContractError("ACL does not allow this authority owner/action/target")
        policy = self._policy(grant["policy_version"])
        current = self.db.execute("SELECT version FROM policy_bindings WHERE action=? AND target=?",
                                  (grant["action"], grant["target"])).fetchone()
        if not current or current[0] != grant["policy_version"]:
            raise ContractError("Policy version is no longer current")
        if set(grant["parameters"]) != set(policy["allowed_parameters"]):
            raise ContractError("Missing or additional operation parameters")
        for name, choices in policy["allowed_parameters"].items():
            if grant["parameters"][name] not in choices:
                raise ContractError(f"Policy rejects parameter {name}")
        if check_resource:
            row = self.db.execute("SELECT * FROM resources WHERE target=?", (grant["target"],)).fetchone()
            if not row or row["version"] != grant["expected_resource_version"]:
                raise ContractError("Resource precondition changed (compare-and-set failed)")
            if json.loads(row["data"])["config_version"] != grant["parameters"]["config_version"]:
                raise ContractError("Target configuration does not match the approved configuration")
        parent_id = grant.get("parent_id")
        seen: set[str] = set()
        while parent_id:
            if parent_id in seen:
                raise ContractError("Delegation cycle")
            seen.add(parent_id)
            row = self.db.execute("SELECT status,data FROM permits WHERE id=?", (parent_id,)).fetchone()
            if not row or row[0] != "authorized" or self._holds(parent_id):
                raise ContractError("Parent permit is not active")
            parent = json.loads(row["data"])
            if parent["expires_at"] <= self.clock.now():
                raise ContractError("Parent permit has expired")
            parent_id = parent.get("parent_id")

    def _grounds(self, grant: dict[str, Any], *, cached: bool) -> None:
        policy = self._policy(grant["policy_version"])
        memo: dict[str, str] = {}
        if self._resolve("basis:policy." + grant["policy_version"], cached, memo) != "active":
            raise ContractError("Policy trust revoked")
        refs = grant["requires"]
        if len(refs) != len(policy["requirements"]):
            raise ContractError("Required evidence set is incomplete or ambiguous")
        supplied: dict[str, dict[str, Any]] = {}
        for item in refs:
            ref = ClaimRef(**item)
            data = self._claim_data(ref.key)
            if data["statement"] in supplied:
                raise ContractError("Duplicate claim statement")
            state = self._resolve(ref.key, cached, memo)
            if state == "conflicted":
                raise EvidenceConflict(f"Active counter-evidence contests: {ref.key}")
            if state != "active":
                raise ContractError(f"Evidence not currently sufficient: {ref.key}")
            if data["artifact_digest"] != grant["artifact_digest"] or data["subject"] != policy["subject"]:
                raise ContractError("Evidence belongs to another artefact or subject")
            if self.clock.now() - data["verification_time"] > policy["max_evidence_age"]:
                raise ContractError("Evidence freshness requirement exceeded")
            supplied[data["statement"]] = data
        for requirement in policy["requirements"]:
            data = supplied.get(requirement["statement"])
            if not data or data["environment"] != requirement["environment"]:
                raise ContractError("Missing mandatory statement or wrong evidence environment")
            if requirement["bind_config"] and data["config_version"] != grant["parameters"]["config_version"]:
                raise ContractError("Readiness evidence does not cover the requested production configuration")

    def authorise(self, *, permit_id: str, executor_id: str, operation_id: str,
                  action: str, target: str, artifact_digest: str,
                  parameters: dict[str, str], claims: tuple[ClaimRef, ...],
                  idempotency_key: str | None = None, ttl: float | None = None) -> dict[str, Any]:
        started = time.perf_counter()
        for item in (permit_id, executor_id, operation_id):
            identifier(item)
        artifact(artifact_digest)
        params = json.loads(canonical(parameters))
        result: dict[str, Any] = {}
        error: ContractError | None = None
        with self.store.transaction():
            try:
                self._require_online()
                row = self.db.execute("SELECT version FROM policy_bindings WHERE action=? AND target=?", (action, target)).fetchone()
                if not row:
                    raise ContractError("No policy for requested action and target")
                policy = self._policy(row[0])
                maximum = policy["short_ttl"] if self.mode in (Mode.C, Mode.D, Mode.CACHED) else policy["long_ttl"]
                lifetime = maximum if ttl is None else finite_number(ttl, "ttl")
                if not 0 < lifetime <= maximum:
                    raise ContractError("Requested permit lifetime exceeds policy")
                resource = self.db.execute("SELECT version FROM resources WHERE target=?", (target,)).fetchone()
                if not resource:
                    raise ContractError("Unknown resource")
                result = {
                    "id": permit_id, "executor_id": executor_id, "authority_owner": executor_id,
                    "operation_id": operation_id, "action": action, "target": target,
                    "artifact_digest": artifact_digest, "parameters": params,
                    "policy_version": row[0], "requires": [r.to_dict() for r in claims],
                    "expected_resource_version": resource[0], "issued_at": self.clock.now(),
                    "expires_at": self.clock.now() + lifetime,
                    "idempotency_key": identifier(idempotency_key or operation_id), "parent_id": None,
                }
                self._metadata_checks(result, check_resource=True)
                self._grounds(result, cached=self.mode == Mode.D)
            except ContractError as exc:
                error = exc
                self._event("authorisation_denied", permit_id, {"reason": str(exc)})
            else:
                self.db.execute("INSERT INTO permits VALUES(?,?,?,?,?,?,?)",
                                (permit_id, canonical(result), "authorized", "policy satisfied", self.clock.now(),
                                 result["authority_owner"], result["operation_id"]))
                self._edge("basis:policy." + row[0], "permit:" + permit_id)
                for ref in claims:
                    self._edge(ref.key, "permit:" + permit_id)
                self._event("authorised", permit_id, result)
        self.metrics.authorisation_ms.append((time.perf_counter() - started) * 1000)
        if error:
            raise error
        return {**result, "status": "authorized"}

    def _permit_status(self, permit_id: str, status: str, reason: str) -> None:
        row = self.db.execute("SELECT status FROM permits WHERE id=?", (permit_id,)).fetchone()
        if row and status == "authorized":
            if row[0] in ("revoked", "expired", "consumed"):
                raise ContractError("Terminal permit cannot be reauthorised")
            if self._holds(permit_id):
                status, reason = "suspended", "one or more holds remain"
        if row and row[0] != status:
            self.db.execute("UPDATE permits SET status=?,reason=?,changed_at=? WHERE id=?",
                            (status, reason, self.clock.now(), permit_id))
            self._event("permit_" + status, permit_id, {"previous": row[0], "reason": reason})

    def permit(self, permit_id: str) -> dict[str, Any]:
        with self.store.transaction():
            row = self.db.execute("SELECT * FROM permits WHERE id=?", (permit_id,)).fetchone()
            if not row:
                raise ContractError("Unknown permit")
            if row["status"] in ("authorized", "suspended") and json.loads(row["data"])["expires_at"] <= self.clock.now():
                self._permit_status(permit_id, "expired", "deadline reached")
                row = self.db.execute("SELECT * FROM permits WHERE id=?", (permit_id,)).fetchone()
            return {**json.loads(row["data"]), "status": row["status"], "reason": row["reason"],
                    "holds": self._holds(permit_id)}

    def _set_basis(self, key: str, validity: str, reason: str) -> None:
        current = self.db.execute("SELECT validity FROM basis WHERE key=?", (key,)).fetchone()
        if not current:
            raise ContractError("Unknown basis")
        if current[0] == "revoked" and validity != "revoked":
            raise ContractError("A revoked version cannot be resurrected; register a new version")
        self.db.execute("UPDATE basis SET validity=?,changed_at=? WHERE key=?", (validity, self.clock.now(), key))
        self._event("basis_" + validity, key, {"reason": reason})
        self._propagate(key, reason)

    def change_basis(self, key: str, validity: str, reason: str) -> None:
        Validity(validity)
        if not reason:
            raise ContractError("A reason is mandatory")
        started = time.perf_counter()
        with self.store.transaction():
            self._set_basis(key, validity, reason)
        self.metrics.invalidation_ms.append((time.perf_counter() - started) * 1000)

    def revoke_claim(self, ref: ClaimRef, reason: str) -> None:
        with self.store.transaction():
            self._claim_data(ref.key)
            self.db.execute("UPDATE claim_validity SET own_status='revoked',effective_status='revoked',reason=?,changed_at=? WHERE key=?",
                            (reason, self.clock.now(), ref.key))
            self._event("claim_validity_revoked", ref.key, {"reason": reason})
            self._propagate(ref.key, reason)

    def _holds(self, permit_id: str) -> list[dict[str, Any]]:
        self.metrics.hold_reads += 1
        return [dict(r) for r in self.db.execute(
            "SELECT kind,hold_id,reason,created_at FROM permit_holds WHERE permit_id=? ORDER BY kind,hold_id", (permit_id,))]

    def _add_hold(self, permit_id: str, kind: str, hold_id: str, reason: str) -> None:
        if kind not in ("operator_hold", "evidence_reassessment", "policy_hold") or not reason:
            raise ContractError("A recognised hold kind and a reason are required")
        identifier(hold_id)
        cur = self.db.execute("INSERT OR IGNORE INTO permit_holds VALUES(?,?,?,?,?)",
                              (permit_id, kind, hold_id, reason, self.clock.now()))
        self.metrics.hold_writes += cur.rowcount
        if cur.rowcount:
            self._event("permit_hold_added", permit_id, {"kind": kind, "hold_id": hold_id, "reason": reason})
        self._permit_status(permit_id, "suspended", reason)

    def _remove_hold(self, permit_id: str, kind: str, hold_id: str, decision: str) -> None:
        cur = self.db.execute("DELETE FROM permit_holds WHERE permit_id=? AND kind=? AND hold_id=?",
                              (permit_id, kind, hold_id))
        self.metrics.hold_writes += cur.rowcount
        if cur.rowcount:
            self._event("permit_hold_released", permit_id,
                        {"kind": kind, "hold_id": hold_id, "decision": decision})

    def _reassess(self, row: sqlite3.Row, reason: str) -> None:
        """Only this routine can release the automatic evidence hold.

        Operator and policy holds are independent blockers and are NEVER removed here.
        """
        if row["status"] not in ("authorized", "suspended"):
            return
        self.metrics.permits_reassessed += 1
        pid = row["id"]
        self._add_hold(pid, "evidence_reassessment", "automatic", reason)
        grant = json.loads(row["data"])
        if grant["expires_at"] <= self.clock.now():
            self._permit_status(pid, "expired", "deadline reached")
            return
        if not self._online():
            return  # retain automatic hold until a subsequent explicit/event reassessment
        # A parent hold temporarily blocks a child but is not an evidence withdrawal.
        parent = grant.get("parent_id")
        while parent:
            p = self.db.execute("SELECT status,data FROM permits WHERE id=?", (parent,)).fetchone()
            if p and p["status"] == "suspended":
                return
            parent = json.loads(p["data"]).get("parent_id") if p else None
        try:
            self._metadata_checks(grant, check_resource=False)
            self._grounds(grant, cached=self.mode == Mode.D)
        except EvidenceConflict as exc:
            if self._policy(grant["policy_version"]).get("conflict_action", "suspend") == "revoke":
                self._permit_status(pid, "revoked", str(exc))
            else:
                self._event("permit_conflict_pending", pid, {"reason": str(exc)})
        except ContractError as exc:
            self._permit_status(pid, "revoked", str(exc))
        else:
            self._remove_hold(pid, "evidence_reassessment", "automatic", "policy reassessment passed")
            self._permit_status(pid, "authorized", "reassessment passed; all holds must be clear")

    def _propagate(self, upstream: str, reason: str, *, include_self: bool = False) -> None:
        if self.mode != Mode.D:
            return
        affected: set[str] = {upstream} if include_self else set()
        pending = [upstream]
        while pending:
            rows = self.db.execute("SELECT downstream FROM edges WHERE upstream=?", (pending.pop(),)).fetchall()
            self.metrics.affected_edge_reads += len(rows)
            for row in rows:
                if row[0] not in affected:
                    affected.add(row[0])
                    pending.append(row[0])
        # Late counter-evidence can point from a NEW claim to an OLD one. Row order
        # is no longer topological. Kahn ordering over the affected dependency DAG.
        indegree = {key: 0 for key in affected}
        children = {key: [] for key in affected}
        for key in affected:
            rows = self.db.execute("SELECT upstream FROM edges WHERE downstream=?", (key,)).fetchall()
            self.metrics.affected_edge_reads += len(rows)
            for r in rows:
                if r[0] in affected:
                    indegree[key] += 1
                    children[r[0]].append(key)
        ready = [key for key, degree in indegree.items() if degree == 0]
        heapq.heapify(ready)
        ordered = []
        while ready:
            key = heapq.heappop(ready)
            ordered.append(key)
            for child in children[key]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, child)
        if len(ordered) != len(affected):
            raise ContractError("Cyclic dependency graph")
        for key in ordered:
            if key.startswith("claim:"):
                data = self._claim_data(key)
                own = self.db.execute("SELECT own_status,effective_status FROM claim_validity WHERE key=?", (key,)).fetchone()
                if own[0] != "active":
                    state = own[0]
                elif data["verification_status"] != "verified":
                    state = "stale"
                else:
                    memo: dict[str, str] = {}
                    state = self._all([self._resolve(data["verifier_basis"], True, memo),
                                       self._expr(data["support"], True, memo)])
                    if state != "revoked" and any(self._resolve(c, True, memo) == "active"
                                                  for c in self._counter_refs(key, data)):
                        state = "conflicted"
                if state != own[1]:
                    self.db.execute("UPDATE claim_validity SET effective_status=?,reason=?,changed_at=? WHERE key=?",
                                    (state, reason, self.clock.now(), key))
                    self._event("claim_validity_changed", key, {"from": own[1], "to": state, "reason": reason})
            elif key.startswith("permit:"):
                row = self.db.execute("SELECT * FROM permits WHERE id=?", (key[7:],)).fetchone()
                if not row:
                    continue
                if row["status"] == "consumed":
                    try:
                        self._grounds(json.loads(row["data"]), cached=True)
                    except ContractError:
                        self._event("completed_operation_needs_review", row["id"], {"reason": reason})
                else:
                    self._reassess(row, reason)

    def revoke_permit(self, permit_id: str, reason: str) -> None:
        with self.store.transaction():
            row = self.db.execute("SELECT status FROM permits WHERE id=?", (permit_id,)).fetchone()
            if not row:
                raise ContractError("Unknown permit")
            if row[0] == "consumed":
                self._event("completed_operation_needs_review", permit_id, {"reason": reason})
            elif row[0] not in ("revoked", "expired"):
                self._permit_status(permit_id, "revoked", reason)
                self._propagate("permit:" + permit_id, reason)

    def suspend_permit(self, permit_id: str, reason: str, *, hold_id: str = "operator") -> None:
        """Trusted operator API; an evidence update can never clear this hold."""
        with self.store.transaction():
            row = self.db.execute("SELECT status FROM permits WHERE id=?", (permit_id,)).fetchone()
            if not row or row[0] not in ("authorized", "suspended"):
                raise ContractError("Only a non-terminal permit can be held")
            self._add_hold(permit_id, "operator_hold", hold_id, reason)
            self._propagate("permit:" + permit_id, reason)

    def add_policy_hold(self, permit_id: str, hold_id: str, reason: str) -> None:
        """Trusted policy-administration API, not a model tool."""
        with self.store.transaction():
            row = self.db.execute("SELECT status FROM permits WHERE id=?", (permit_id,)).fetchone()
            if not row or row[0] not in ("authorized", "suspended"):
                raise ContractError("Only a non-terminal permit can be held")
            self._add_hold(permit_id, "policy_hold", hold_id, reason)
            self._propagate("permit:" + permit_id, reason)

    def _release_explicit_hold(self, permit_id: str, kind: str, hold_id: str, decision: str) -> None:
        self._require_online()
        row = self.db.execute("SELECT * FROM permits WHERE id=?", (permit_id,)).fetchone()
        if not row or row["status"] != "suspended":
            raise ContractError("Only a suspended permit may be explicitly resumed")
        grant = json.loads(row["data"])
        if grant["expires_at"] <= self.clock.now():
            raise ContractError("Permit has expired")
        if not self.db.execute("SELECT 1 FROM permit_holds WHERE permit_id=? AND kind=? AND hold_id=?",
                               (permit_id, kind, hold_id)).fetchone():
            raise ContractError("Matching hold does not exist")
        self._metadata_checks(grant, check_resource=True)
        self._grounds(grant, cached=False)
        self._remove_hold(permit_id, kind, hold_id, decision)
        self._remove_hold(permit_id, "evidence_reassessment", "automatic", "explicit revalidation passed")
        self._permit_status(permit_id, "authorized", decision)
        self._propagate("permit:" + permit_id, decision)

    def resume_permit(self, permit_id: str, *, hold_id: str = "operator") -> None:
        with self.store.transaction():
            self._release_explicit_hold(permit_id, "operator_hold", hold_id, "operator explicitly released hold")

    def release_policy_hold(self, permit_id: str, hold_id: str, *, decision_ref: str) -> None:
        """Policy authority must attest its external obligation; core checks all known conditions."""
        if not decision_ref:
            raise ContractError("Policy release needs an auditable decision reference")
        with self.store.transaction():
            self._release_explicit_hold(permit_id, "policy_hold", hold_id, decision_ref)

    def reassess_permit(self, permit_id: str) -> dict[str, Any]:
        """Explicit re-evaluation in all modes; cannot clear operator/policy holds."""
        with self.store.transaction():
            row = self.db.execute("SELECT * FROM permits WHERE id=?", (permit_id,)).fetchone()
            if not row:
                raise ContractError("Unknown permit")
            self._reassess(row, "explicit evidence reassessment")
            self._propagate("permit:" + permit_id, "explicit evidence reassessment")
        return self.permit(permit_id)

    def delegate(self, parent_id: str, authenticated_parent: str, child_executor: str,
                 child_permit_id: str, *, ttl: float | None = None) -> dict[str, Any]:
        """Narrow delegation: the SAME operation only, shared one-effect budget.

        General workflow delegation, arbitrary scope languages and budget brokers
        are deliberately not implemented.
        """
        identifier(child_executor)
        identifier(child_permit_id)
        with self.store.transaction():
            self._require_online()
            row = self.db.execute("SELECT * FROM permits WHERE id=?", (parent_id,)).fetchone()
            if not row or row["status"] != "authorized" or self._holds(parent_id):
                raise ContractError("Parent permit is not active")
            grant = json.loads(row["data"])
            if grant["executor_id"] != authenticated_parent:
                raise ContractError("Only the authenticated parent executor can delegate")
            remaining = grant["expires_at"] - self.clock.now()
            lifetime = remaining if ttl is None else finite_number(ttl, "ttl")
            if not 0 < lifetime <= remaining:
                raise ContractError("Delegation cannot extend the parent's lifetime")
            self._metadata_checks(grant, check_resource=True)
            self._grounds(grant, cached=False)
            child = {**grant, "id": child_permit_id, "executor_id": child_executor,
                     "parent_id": parent_id, "expires_at": self.clock.now() + lifetime}
            self.db.execute("INSERT INTO permits VALUES(?,?,?,?,?,?,?)",
                            (child_permit_id, canonical(child), "authorized", "narrow delegation", self.clock.now(),
                             child["authority_owner"], child["operation_id"]))
            self._edge("permit:" + parent_id, "permit:" + child_permit_id)
            for item in child["requires"]:
                self._edge(ClaimRef(**item).key, "permit:" + child_permit_id)
            self._edge("basis:policy." + child["policy_version"], "permit:" + child_permit_id)
            self._event("delegated", child_permit_id, child)
            return {**child, "status": "authorized"}

    def _request(self, grant: dict[str, Any], params: dict[str, str], artefact: str) -> dict[str, Any]:
        return {k: grant[k] for k in ("authority_owner", "operation_id", "action", "target")} | {
            "parameters": params, "artifact_digest": artefact,
        }

    def execute(self, permit_id: str, executor_id: str, *, parameters: dict[str, str] | None = None,
                artifact_digest: str | None = None, idempotency_key: str | None = None,
                lose_ack: bool = False, crash_before_commit: bool = False) -> dict[str, Any]:
        """A local resource adapter: checks, dedupe record and effect share a transaction.

        Authenticated executor identities are supplied by the caller of this INTERNAL
        API; an HTTP adapter would have to establish them rather than trust a string.
        """
        started = time.perf_counter()
        result: dict[str, Any] = {}
        error: ContractError | None = None
        replay = False
        with self.store.transaction():
            try:
                row = self.db.execute("SELECT * FROM permits WHERE id=?", (permit_id,)).fetchone()
                if not row:
                    raise ContractError("Unknown permit")
                grant = json.loads(row["data"])
                if grant["executor_id"] != executor_id:
                    raise ContractError("Permit is bound to a different executor")
                params = json.loads(canonical(parameters if parameters is not None else grant["parameters"]))
                art = grant["artifact_digest"] if artifact_digest is None else artifact_digest
                key = grant["idempotency_key"] if idempotency_key is None else idempotency_key
                if params != grant["parameters"] or art != grant["artifact_digest"] or key != grant["idempotency_key"]:
                    raise ContractError("Request differs from the immutable permit binding")
                request = self._request(grant, params, art)
                fingerprint = digest(request)
                # A receipt read is not a new execution. Permit may since have been revoked.
                previous = self.db.execute("SELECT * FROM operations WHERE executor=? AND idempotency_key=?",
                                           (grant["authority_owner"], key)).fetchone()
                if previous:
                    if previous["fingerprint"] != fingerprint:
                        raise ContractError("Idempotency key reused with a different caller intent or parameters")
                    result = json.loads(previous["receipt"])
                    replay = True
                    self.metrics.idempotent_replays += 1
                    self._event("receipt_replayed", grant["operation_id"], {"permit_id": permit_id})
                else:
                    if self.db.execute("SELECT 1 FROM operations WHERE executor=? AND operation_id=?",
                                       (grant["authority_owner"], grant["operation_id"])).fetchone():
                        raise ContractError("Logical operation already exists under another idempotency key")
                    if row["status"] != "authorized" or self._holds(permit_id):
                        raise ContractError(f"Permit is {row['status']} or has active holds")
                    if grant["expires_at"] <= self.clock.now():
                        self._permit_status(permit_id, "expired", "deadline reached")
                        raise ContractError("Permit has expired")
                    if self.mode != Mode.A:
                        self._require_online()
                    self._metadata_checks(grant, check_resource=True)
                    if self.mode != Mode.A:
                        try:
                            self._grounds(grant, cached=self.mode == Mode.D)
                        except EvidenceConflict:
                            self._add_hold(permit_id, "evidence_reassessment", "automatic", "active counter-evidence")
                            if self._policy(grant["policy_version"]).get("conflict_action", "suspend") == "revoke":
                                self._permit_status(permit_id, "revoked", "counter-evidence policy")
                            raise
                        except ContractError:
                            self._add_hold(permit_id, "evidence_reassessment", "automatic", "execution-time revalidation failed")
                            raise
                    # A slow check must not consume a permit which expired during validation.
                    if grant["expires_at"] <= self.clock.now():
                        self._permit_status(permit_id, "expired", "expired during revalidation")
                        raise ContractError("Permit expired during revalidation")
                    self._event("operation_started", grant["operation_id"], {"permit_id": permit_id})
                    before = self.db.execute("SELECT version,data FROM resources WHERE target=?", (grant["target"],)).fetchone()
                    new_state = {"artifact_digest": art, "config_version": params["config_version"]}
                    self.db.execute("UPDATE resources SET version=version+1,data=? WHERE target=? AND version=?",
                                    (canonical(new_state), grant["target"], grant["expected_resource_version"]))
                    if crash_before_commit:
                        # Deliberately unhandled: rolls the ENTIRE local transaction back.
                        raise RuntimeError("simulated resource crash before commit")
                    result = {"operation_id": grant["operation_id"], "execution_status": "executed",
                              "target": grant["target"], "resource_version": before["version"] + 1,
                              "artifact_digest": art, "config_version": params["config_version"],
                              "outcome_verified": False}
                    self.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,?)",
                                    (grant["authority_owner"], grant["operation_id"], key, fingerprint,
                                     canonical(request), canonical(result), int(not lose_ack), self.clock.now()))
                    # Shared single-effect budget across parent and delegated permits.
                    for p in self.db.execute("SELECT id,data,status FROM permits WHERE authority_owner=? AND operation_id=?",
                                             (grant["authority_owner"], grant["operation_id"])).fetchall():
                        d = json.loads(p["data"])
                        if (d["authority_owner"], d["operation_id"]) == (grant["authority_owner"], grant["operation_id"]):
                            if p["status"] in ("authorized", "suspended"):
                                self._permit_status(p["id"], "consumed", "logical operation committed")
                    self.metrics.resource_effects += 1
                    self._event("operation_executed", grant["operation_id"], result)
            except ContractError as exc:
                error = exc
                self._event("execution_denied", permit_id, {"reason": str(exc)})
        self.metrics.execution_ms.append((time.perf_counter() - started) * 1000)
        if error:
            raise error
        if lose_ack and not replay:
            raise UncertainOutcome("Acknowledgement lost; reconcile or replay the exact idempotency key")
        return {**result, "replayed": replay}

    def prepare_external(self, permit_id: str, executor_id: str) -> dict[str, Any]:
        """Validate a dispatch without changing the local resource.

        This INTERNAL hook does not make remote execution atomic. A cooperating
        resource adapter must enforce the bound generation and resource version.
        The remote adapter also fences all relevant later authority mutations.
        """
        error: ContractError | None = None
        grant: dict[str, Any] = {}
        with self.store.transaction():
            try:
                self._require_online()
                row = self.db.execute("SELECT * FROM permits WHERE id=?", (permit_id,)).fetchone()
                if not row:
                    raise ContractError("Unknown permit")
                grant = json.loads(row["data"])
                if grant["executor_id"] != executor_id:
                    raise ContractError("Permit belongs to another executor")
                if row["status"] != "authorized" or self._holds(permit_id):
                    raise ContractError("Permit is not active")
                if grant["expires_at"] <= self.clock.now():
                    self._permit_status(permit_id, "expired", "external dispatch deadline")
                    raise ContractError("Permit has expired")
                self._metadata_checks(grant, check_resource=False)
                if self.mode != Mode.A:
                    self._grounds(grant, cached=self.mode == Mode.D)
                if grant["expires_at"] <= self.clock.now():
                    raise ContractError("Permit expired during external validation")
                self._event("external_dispatch_validated", permit_id, {"operation_id": grant["operation_id"]})
            except ContractError as exc:
                error = exc
                self._event("external_dispatch_denied", permit_id, {"reason": str(exc)})
        if error:
            raise error
        return grant

    def reconcile(self, permit_id: str, executor_id: str) -> dict[str, Any]:
        """Read an existing operation receipt; never create or repeat an effect."""
        with self.store.transaction():
            row = self.db.execute("SELECT data FROM permits WHERE id=?", (permit_id,)).fetchone()
            if not row:
                raise ContractError("Unknown permit")
            grant = json.loads(row[0])
            if grant["executor_id"] != executor_id:
                raise ContractError("Unauthorised receipt read")
            row = self.db.execute("SELECT * FROM operations WHERE executor=? AND operation_id=?",
                                  (grant["authority_owner"], grant["operation_id"])).fetchone()
            if not row:
                return {"operation_id": grant["operation_id"], "execution_status": "unknown"}
            intended = self._request(grant, grant["parameters"], grant["artifact_digest"])
            if row["fingerprint"] != digest(intended):
                raise ContractError("Operation receipt belongs to different immutable intent")
            self.db.execute("UPDATE operations SET acknowledged=1 WHERE executor=? AND operation_id=?",
                            (grant["authority_owner"], grant["operation_id"]))
            self._event("operation_reconciled", grant["operation_id"], {"permit_id": permit_id})
            return json.loads(row["receipt"])

    def events(self) -> list[dict[str, Any]]:
        with self.store.transaction():
            return [{**dict(row), "data": json.loads(row["data"])} for row in self.db.execute("SELECT * FROM events ORDER BY sequence")]

    def export(self) -> dict[str, Any]:
        """No verifier secrets are exported. Public demo evidence is not confidential."""
        with self.store.transaction():
            return {
                "mode": self.mode.value,
                "basis": [dict(row) for row in self.db.execute("SELECT * FROM basis ORDER BY key")],
                "claims": [self._claim_view(r["key"])
                           for r in self.db.execute("SELECT key FROM claims ORDER BY rowid").fetchall()],
                "permits": [{**json.loads(r["data"]), "status": r["status"], "reason": r["reason"]}
                            for r in self.db.execute("SELECT * FROM permits ORDER BY rowid")],
                "permit_holds": [dict(r) for r in self.db.execute("SELECT * FROM permit_holds ORDER BY permit_id,kind,hold_id")],
                "counter_evidence": [dict(r) for r in self.db.execute("SELECT l.*,s.active,s.reason AS status_reason FROM counter_links l JOIN counter_link_status s ON l.id=s.id ORDER BY l.id")],
                "evidence": [{"evidence_ref": r["evidence_ref"], "signed_report": json.loads(r["report_json"]),
                              "signature": r["signature"], "algorithm": r["algorithm"],
                              "content_digest": r["content_digest"], "procedure_version": r["procedure_version"],
                              "results": json.loads(r["content_json"]) if r["content_json"] else None}
                             for r in self.db.execute("SELECT * FROM evidence_records ORDER BY evidence_ref")],
                "resources": [{"target": r["target"], "version": r["version"], **json.loads(r["data"])}
                              for r in self.db.execute("SELECT * FROM resources")],
                "edges": [dict(r) for r in self.db.execute("SELECT * FROM edges ORDER BY upstream,downstream")],
                "operations": [{"executor_namespace": r["executor"], "operation_id": r["operation_id"],
                                "receipt": json.loads(r["receipt"]), "acknowledged": bool(r["acknowledged"])}
                               for r in self.db.execute("SELECT * FROM operations")],
                "events": [{**dict(r), "data": json.loads(r["data"])} for r in self.db.execute("SELECT * FROM events ORDER BY sequence")],
            }
