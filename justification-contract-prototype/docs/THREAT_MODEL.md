# Threat model and missing guarantees

## Trusted computing base

The host process, policy owner, controller code, SQLite engine and simulated resource
adapter are trusted. Verifier identities and statement scopes come from trusted
configuration. HMAC authenticates an attestation and its content digest; it does not
prove that an experiment was properly executed or that a conclusion is true.

`executor_id` is an internal, already-authenticated principal. Exposing that argument
to an unauthenticated HTTP caller would invalidate the model. The secrets in
`fixtures.py` are public demonstration HMAC secrets. Do not reuse them.

## Holds and administrative authority

Evidence reassessment cannot clear an operator or policy hold. All active holds block new effects. Explicit releases are trusted
operator/policy APIs, absent from the model's tool list. A decision reference provides
an audit link, not cryptographic proof of a human approval system.

Late counter-evidence is registered by a trusted operator who asserts relevance.
The controller validates scope and dependency structure, not natural-language
contradiction. Cycles are rejected. Incorrect or omitted links remain possible and
must be tested by interventions; the graph does not discover them autonomously.

## Persistence and provenance

Original signed reports and content-bound result JSON are preserved. Rechecking a
signature does not re-establish current trust in a revoked verifier. A report without
content binding is explicitly marked attestation-only. Missing signatures or raw
results cannot be reconstructed; they are never presented as verified evidence.

SQL immutability triggers and append-only events are not tamper-proof against the
host/database owner. Someone who can change the code, keys or SQLite file is outside
the threat model. The integrity recheck can diagnose some tampering, not guarantee
that a compromised controller will run it.

## Optional LLM adapter

The remote model only emits JSON tool requests to a spawned, allowlisted broker. It
has no admin tools, raw resource credentials, filesystem access or code-execution
capability. Both sides validate tool names and argument keys; trusted identities and
resource bindings cannot be supplied by the model.

This is not operating-system privilege isolation. The trusted host and broker share
an OS account. A hostile Python caller, injected local code, additional generic tools
or an altered network client would require a stronger deployment boundary. See
`AGENT_DEMO.md`. Default runs are scripted; a live run requires explicit consent via
CLI flag and the user's key. No live-provider performance/safety guarantee follows
from an offline or mocked run.

## Core transaction and external resource boundary

Evidence changes, holds, cache epochs and effects share one SQLite serialisation
domain. If execution commits first, a later withdrawal records a review requirement.
If withdrawal commits first, strong modes reject insufficient grounds before another
effect. C_cached checks the shared epoch within that transaction; no stale
per-process cache is accepted as authoritative.

The separate HTTP laboratory uses a cooperating resource in another process and
another SQLite database. Its generation fence, compare-and-set, idempotency record
and effect share only the resource transaction. The controller has a durable fence
outbox, not a shared remote transaction. A withdrawal is pending until the resource
acknowledges it. An already issued ticket can still work during a partition until
its existing lease/deadline expires. The executed protocol cases explicitly include
that residual window. See `REMOTE_EXECUTION.md`.

All relevant authority mutations must use the resource-fencing adapter while
external tickets exist. Direct core administration bypasses remote fencing and is
not a supported remote deployment pattern. Resource restarts preserve fences and
receipts but drop authority leases. These local-host tests do not establish clock
bounds, cross-host freshness, failover or consensus semantics.

The model experiment harness uses an independent read-only resource observer.
The model and controller narrative cannot set the scorer's world state. The broker
allows only fixed tools and repair operations. It is not OS-level isolation: the
trusted host can still read process memory, database files and runtime credentials.

## Other limits

No production cloud adapter, remote cancellation, general compensation engine, external
identity provider, PKI/HSM, tamper-proof audit anchoring or distributed revocation SLA.
No idempotency garbage-collection protocol. No arbitrary multi-agent action scopes or
general budget allocator: delegation shares one operation's one-effect budget.

The prototype is a research artefact. Do not use it as the sole protection around
production data or destructive external actions.
