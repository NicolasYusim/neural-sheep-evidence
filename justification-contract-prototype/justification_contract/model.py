"""Small, explicit data model. Wire identifiers intentionally use ASCII names."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import hmac
import json
import math
import re
import time
from typing import Any


class ContractError(Exception):
    """A validation or policy decision rejected a request."""


class EvidenceConflict(ContractError):
    """An otherwise usable claim has active, explicitly linked counter-evidence."""


class UncertainOutcome(ContractError):
    """The simulated service committed, but its acknowledgement was lost."""


class Mode(str, Enum):
    A = "A"  # ACL + tests checked at issue time
    B = "B"  # A + full transitive revalidation at execution
    C = "C"  # B + short-lived permits
    D = "D"  # C + synchronous indexed dependency invalidation
    CACHED = "C_cached"  # C + transactional registry-epoch cache (no reverse graph)


class Verification(str, Enum):
    PROPOSED = "proposed"
    VERIFIED = "verified"
    UNKNOWN = "unknown"
    REJECTED = "rejected"


class Validity(str, Enum):
    ACTIVE = "active"
    STALE = "stale"
    REVOKED = "revoked"


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(value).encode()).hexdigest()


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value):
        raise ContractError(f"Invalid identifier: {value!r}")
    return value


def artifact(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ContractError("A full lowercase SHA-256 artefact digest is required")
    return value


def finite_number(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError(f"{label} must be finite")
    return float(value)


@dataclass(frozen=True)
class ClaimRef:
    claim_id: str
    revision: int

    def __post_init__(self) -> None:
        identifier(self.claim_id)
        if type(self.revision) is not int or self.revision < 1:
            raise ContractError("Claim revision must be a positive integer")

    @property
    def key(self) -> str:
        return f"claim:{self.claim_id}@{self.revision}"

    def to_dict(self) -> dict[str, Any]:
        return {"claim_id": self.claim_id, "revision": self.revision}


# Expressions contain an exact node reference or one AND/OR operator. Empty
# expressions are disallowed: the caller cannot silently remove a precondition.
def expression_refs(expr: Any, depth: int = 0) -> set[str]:
    if depth > 32:
        raise ContractError("Dependency expression is too deep")
    if isinstance(expr, str):
        if not expr.startswith(("basis:", "claim:")):
            raise ContractError("Expressions may reference basis nodes or exact claim revisions")
        return {expr}
    if not isinstance(expr, dict) or len(expr) != 1:
        raise ContractError("Expected a node reference, all_of, or any_of")
    op, items = next(iter(expr.items()))
    if op not in ("all_of", "any_of") or not isinstance(items, list) or not items:
        raise ContractError("AND/OR must have a non-empty list of operands")
    result: set[str] = set()
    for item in items:
        result.update(expression_refs(item, depth + 1))
    return result


@dataclass(frozen=True)
class Report:
    """A verifier's statement; the signature covers every field."""
    ref: ClaimRef
    statement: str
    subject: str
    artifact_digest: str
    environment: str
    config_version: str
    verification_status: str
    evidence_ref: str
    verification_time: float
    verifier_version: str
    support: Any
    contradicts: tuple[str, ...] = ()
    operation_id: str | None = None
    evidence_digest: str | None = None
    procedure_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            **self.ref.to_dict(),
            "statement": self.statement, "subject": self.subject,
            "artifact_digest": self.artifact_digest, "environment": self.environment,
            "config_version": self.config_version,
            "verification_status": self.verification_status,
            "evidence_ref": self.evidence_ref, "verification_time": self.verification_time,
            "verifier_version": self.verifier_version,
            "support": self.support, "contradicts": list(self.contradicts),
            "operation_id": self.operation_id,
        }
        # Attestation-only reports omit the optional content-binding fields.
        if self.evidence_digest is not None:
            result["evidence_digest"] = self.evidence_digest
        if self.procedure_version is not None:
            result["procedure_version"] = self.procedure_version
        return result

    def sign(self, secret: bytes) -> str:
        return hmac.new(secret, canonical(self.to_dict()).encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class RequiredClaim:
    statement: str
    environment: str
    bind_config: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"statement": self.statement, "environment": self.environment,
                "bind_config": self.bind_config}


@dataclass(frozen=True)
class Policy:
    version: str
    action: str
    target: str
    subject: str
    requirements: tuple[RequiredClaim, ...]
    allowed_parameters: dict[str, tuple[str, ...]]
    max_evidence_age: float = 3600.0
    short_ttl: float = 5.0
    long_ttl: float = 600.0
    conflict_action: str = "suspend"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version, "action": self.action, "target": self.target,
            "subject": self.subject, "requirements": [r.to_dict() for r in self.requirements],
            "allowed_parameters": self.allowed_parameters,
            "max_evidence_age": self.max_evidence_age,
            "short_ttl": self.short_ttl, "long_ttl": self.long_ttl,
            "conflict_action": self.conflict_action,
        }


@dataclass
class ManualClock:
    value: float = 1795860000.0

    def now(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        seconds = finite_number(seconds, "seconds")
        if seconds < 0:
            raise ContractError("Clock cannot move backwards")
        self.value += seconds


class RealClock:
    def now(self) -> float:
        return time.time()


@dataclass
class Metrics:
    node_reads: int = 0
    edge_writes: int = 0
    affected_edge_reads: int = 0
    permits_reassessed: int = 0
    audit_events: int = 0
    checks: int = 0
    cache_reads: int = 0
    cache_writes: int = 0
    epoch_reads: int = 0
    hold_reads: int = 0
    hold_writes: int = 0
    evidence_checks: int = 0
    resource_effects: int = 0
    idempotent_replays: int = 0
    authorisation_ms: list[float] = field(default_factory=list)
    execution_ms: list[float] = field(default_factory=list)
    invalidation_ms: list[float] = field(default_factory=list)

    @property
    def work_units(self) -> int:
        # Explicit toy proxy, NOT CPU instructions, billing, or monetary cost.
        return (self.node_reads + self.edge_writes + self.affected_edge_reads
                + self.permits_reassessed + self.audit_events + self.checks
                + self.cache_reads + self.cache_writes + self.epoch_reads
                + self.hold_reads + self.hold_writes + self.evidence_checks)
