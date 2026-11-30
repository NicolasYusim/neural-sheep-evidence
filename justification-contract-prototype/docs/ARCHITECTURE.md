# Architecture and semantics

## Trust and separation

The host, policy owner, controller, SQLite engine and local resource adapter are the
trusted computing base. The model may propose a claim or request a fixed action; it
cannot assign verification status, register evidence, alter a policy or clear a hold.
All public Python administrative methods are **trusted internal APIs**, not network
endpoints. `executor_id` arrives already authenticated by that trusted caller.

```text
operator / policy authority       verifier + signed evidence
             \                            /
              controller + immutable records
                 |    current validity projection
                 |    independent permit holds
                 v
            local resource adapter
       checks + deduplication + effect + receipt
                one SQLite transaction
                 |
          separate outcome observation
```

The optional agent adapter has a separate process and a closed tool surface. Its
model does not receive the controller object, database access, verifier keys or a
shell. See `AGENT_DEMO.md` for the exact boundary and its limitations.

## Three lifecycles

A claim has an immutable verification result (`proposed`, `verified`, `unknown` or
`rejected`) and a separate current-validity projection (`active`, `stale`, `revoked`).
`unknown` is not false. An otherwise applicable unverified claim is not sufficient
for authorisation. A new verification produces the next exact claim revision.

A permit has immutable bindings and mutable operational status: `authorized`,
`suspended`, `revoked`, `expired` or `consumed`. An unsuccessful authorisation is an
audit event, not a usable permit. Permits bind exact revisions, never a latest alias.

An operation may commit or remain unknown to its caller. A durable receipt says an
effect occurred. Checking the result creates another claim; it does not turn a permit
into an `outcome_verified` object. An uncertain result is reconciled before retrying.

Revocation changes current applicability, not the historical signed report. Revoked
procedure versions cannot be revived. Rechecking a corrected procedure needs a new
version, a new claim revision and a fresh permit decision.

## Evidence records

An HMAC authenticates canonical report JSON, including an optional content digest
and procedure version. Content-bound registration requires the matching raw JSON
results. Original reports and results are retrievable by `evidence_ref`; evidence
records and claim revisions reject ordinary SQL UPDATE/DELETE operations.

The evidence-check API distinguishes:

- signature validity and claim binding;
- content integrity and whether that content is covered by the signature;
- current verifier trust and current claim applicability.

These checks do not establish that the test was adequate. Demo HMAC secrets are
publicly known fixtures, not production keys. Attestation-only submissions are
labelled explicitly and cannot establish content-bound integrity. Missing evidence
is reported as unavailable; the controller never invents a signature or raw results.

## Dependency semantics

Support expressions use exact nodes and non-empty `all_of`/`any_of`. An OR branch
can retain sufficient support when another branch fails. Explicit active
counter-evidence prevents admission; multiple claims are not votes.

Initial reports reference existing nodes. Later `counter_links` reference an exact
target revision and an existing verified counter-claim with matching subject and
artefact. A separate status/event records withdrawal of that link. Semantic relevance
is supplied by a trusted operator, not inferred by the controller. Cycles, including
historical counter-link cycles, are rejected.

D traverses reverse dependencies, topologically orders the affected subgraph and
updates it in the same transaction. Later counter-claims can point to older targets,
so insertion order is not a valid topological order. A conflict is represented
internally as `conflicted`, surfaced as stale/contested. Policy chooses suspension
(default) or revocation for conflict.

B/C recursively evaluate the same graph on demand. C_cached retains the result
against a transactional registry epoch. Any basis mutation, claim registration,
explicit claim withdrawal or counter-link status change increments that epoch.
Policy, ACL, holds, resource version, permit expiry and direct-claim freshness are
checked for each request outside the cached resolution. Cache rows share rollback
and visibility with evidence. This is a coarse cache, not an incremental graph.

## Independent holds

`permit_holds` has distinct operator, policy and evidence-reassessment entries, each
with an ID. A permit can be active only when all holds are clear. Automatic evidence
reassessment may remove only its own automatic entry. Explicit operator/policy
release revalidates the known requirements; failure leaves the hold in place.

A suspended parent blocks a child without permanently revoking it merely because
of that hold. Releasing the parent can remove the child's automatic parent-related
block, never its own operator or policy holds. Parent revocation is terminal.

A registry outage retains the automatic hold. Restoring connectivity alone does not
silently resume a pending decision; a later supported event or `reassess_permit()`
performs the decision. The aggregated permit status is checked with the hold table
at the execution boundary.

## Policy, permission and scope

Policy specifies mandatory statement types, evidence environments and parameter
constraints. Evidence must bind the expected artefact and subject. Production
readiness must cover the requested target configuration. A matching artefact digest
is not proof of environment equivalence.

A permit binds executor, authority owner, operation ID, action/target, exact evidence
revisions, artefact, policy version, parameters, resource version, idempotency key and
expiry. Evidence freshness currently applies to direct policy-required claims;
transitive assumptions have explicitly managed validity, not independent time leases.

General natural-language inference, automatic discovery of omitted obligations and
probabilistic truth assessment are outside scope.

## Local execution and retry semantics

The adapter implements a simulated deployment: storing a digest/configuration and
incrementing a resource version. `BEGIN IMMEDIATE` serialises the grounds check,
resource compare-and-set, idempotency record, receipt and effect. A crash before
commit rolls back all of them. Permit expiry is checked again after revalidation.

Deduplication is scoped to the original authority owner. The request fingerprint
binds the logical operation and immutable parameters. Reusing a key for different
intent is rejected; changing the key cannot repeat the same logical operation.

After a lost acknowledgement, reconciliation reads the receipt. Replaying a committed
receipt is not a new effect and can occur after the execution permit is withdrawn.
No receipt means unknown, not failure. The model-facing tool does not expose a way
to choose a fresh key or a different executor. Records currently have no retention
limit; remote retries require a separate retention and recovery contract.

## Delegation and completed effects

Delegation hands off the same operation only. Child lifetimes cannot exceed the
parent's; all ancestors are checked. The original operation namespace shares a
single-effect budget. This is not a general multi-operation budget allocator.

Withdrawal after completion emits `completed_operation_needs_review`. It does not
roll back the world. External cancellation, compensation and distributed TOCTOU
protection require resource-specific mechanisms absent from this local adapter.

## Persistence

Package version is 0.1.0. A schema marker identifies the local SQLite layout.
If the marker is missing, suspended permits retain conservative operator holds.
An existing database cannot change modes in place; compare modes in separate databases.

All stored timestamps are UTC Unix seconds. Correctness fixtures use a manual clock;
latency uses `perf_counter`. Cross-host clock guarantees are not implemented.


## Resource and agent laboratories

`remote_authority.py` binds validated dispatches to a resource generation and uses
an acknowledged-fence outbox. `remote.py` runs the protected resource over actual
loopback HTTP, with its own persistence. The resource owns the only atomic effect
boundary. See `REMOTE_EXECUTION.md` for pending/acknowledged revocation, leases and
remote idempotency; this is not cross-database atomicity.

`agent_trials.py` freezes paired task/memory/controller conditions. `trial_broker.py`
keeps administrative capabilities out of the model tool surface. The supervisor
observes actual service state using a separate read-only credential. Native model
adapters are in `trial_providers.py`; no model-generated code is executed. Only a
recorded native-provider run can be described as an LLM experiment. Scripted driver
runs are capability-boundary and scoring checks. See `AGENT_EXPERIMENTS.md`.
