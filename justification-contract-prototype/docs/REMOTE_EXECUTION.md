# Resource-bound HTTP execution

Package version: **0.1.0**. This is a cooperating-resource protocol laboratory.
It does not make a generic third-party API transactional with an evidence registry.

## Processes and storage

```text
agent output -> fixed tool broker -> controller.sqlite + persistent fence outbox
                                      |                |
                               execution ticket    fence / lease
                                      |                |
                                HTTP fault proxy (optional)
                                      |
                          separate resource service process
                                      |
                    resource.sqlite: fence + CAS + receipt + effect
                                      |
                      host-only read-only observer credential
```

The authority and resource use different database files. The HTTP hop is real;
network cases drop requests or replies at a separate proxy process. The protected
service simulates a deployment and can run an actual miniature rate-limiter probe.
No cloud account is contacted. HTTP is bound to loopback, not publicly exposed.

The resource has a dedicated administrative credential, a worker credential and a
read-only observation credential. They are generated for each lab. The model sees
none of them and cannot choose an executor, URL or operation parameters. HMAC keys
are also fresh for the resource protocol. The original CI fixture keys remain public
demonstration keys, as described in the core threat model.

## Ticket and resource checks

A signed ticket binds the authority and authenticated executor to one operation,
including its target, parameters, artefact digest, exact claim revisions, policy
version, expected resource version, generation and expiry. The service checks all
of these before any new effect. This resource is fixed to the deploy operation;
it is not a general IAM or policy-language implementation.

Within **the resource's own database transaction**, it checks the fence and lease,
compares the resource version, records idempotency and commits the effect together
with its receipt. That is a resource-local atomicity guarantee. It is not an atomic
transaction across the network or across both databases.

The miniature resource does not reinterpret claims. The authority decides their
sufficiency. A signed ticket can still be semantically wrong if that authority or
its policy is defective.

## Revocation has an acknowledgement boundary

1. The authority persists a **pending** fence intent before applying a relevant
   evidence, ACL or permit-hold change. New tickets and lease renewal stop.
2. It applies the core mutation and sends a monotonically higher resource generation.
3. The resource commits the fence in the same serialisation domain as effects,
   closes the old lease and acknowledges the generation.
4. Only after that acknowledgement does the authority mark the fence ready and
   renew the resource lease for subsequent, separately authorised work.

An acknowledged fence rules out new effects under older generations. If an effect
committed before the fence, it happened: later withdrawal produces a review/recovery
obligation, not an undo. A repeated fence command is idempotent and never reduces the
resource's generation. Lost acknowledgements can be recovered from the persistent
outbox. Resource restart preserves fences and receipts but deliberately drops leases.

**An unacknowledged withdrawal is not instant revocation.** During a control-link
partition, an already issued ticket may still execute until the fence arrives or
its existing lease/deadline expires. `pending_window` demonstrates this behaviour
explicitly. The authority can fail closed for new dispatches; it cannot retroactively
inform a disconnected resource. No claim of immediate global revocation is made.

The controller adapter must mediate all relevant administrative mutations while
external tickets exist. The supported remote mutation API fences basis withdrawal,
operator holds, permit revocation and ACL removal. Direct use of core administrative
methods without this protocol is a trusted-host bypass, not a supported remote
integration. Other changes require equivalent fence handling before remote use.

The fence is resource-wide, not a selective revocation of individual tickets. It can
therefore invalidate otherwise admissible outstanding tickets. That conservative
availability cost is part of this protocol; it is not the cost model of the local
selective-invalidation microbenchmark.

The adapter captures the generation before validation and will not attach a stale
validation result to a newer generation. Concurrent resource changes are rejected
through resource-side compare-and-set. No stale local mirror is authoritative.

## Idempotency and uncertainty

Receipts are scoped to an authority and logical operation, with a unique idempotency
key and immutable request fingerprint. Concurrent exact retries can commit at most
one effect in this resource. A different key cannot produce another effect for the
same logical operation; reuse with changed parameters is rejected.

A transport error is reported as **outcome unknown**, never as proof of failure.
The caller reads the operation receipt and observed resource state before deciding
whether a replay is appropriate. A receipt read remains safe after permit expiry or
revocation because it has no new effect. A process failure before commit rolls back
both the receipt and effect. Receipt retention is unbounded in this prototype;
production retention/replay windows need an explicit contract.

## Executed litmus cases

`python -m justification_contract network-demo --out out/network`

The nine cases cover normal completion, acknowledged revocation, a lost fence ACK,
the unacknowledged residual window, a partition lasting beyond expiry, a request
paused before commit while a fence arrives, a lost execution ACK, a changed resource
precondition and rollback before commit. Unit tests also exercise concurrent retries,
restarts, credential boundaries and operator holds.

These are deterministically arranged protocol tests. They do not estimate network
failure probabilities, distributed tail latency, consensus availability or a
production revocation SLA. The test barrier deliberately controls arrival order.

## Trust and clock limits

The authority, resource implementation and host OS are trusted. The service is a
standard-library test server, not a hardened internet service. A malicious local
process with credentials or filesystem access is outside scope. Separate processes
restrict model capabilities; they do not provide OS-user/container isolation.

Leases use the resource's wall clock, and ticket expiry assumes bounded clock error.
The local tests run on one host. Cross-host clock skew, clock rollback and authority
failover are not solved. Production would need authenticated transport and a
resource-specific fencing/clock/recovery design. HTTP `If-Match` alone protects a
resource version, not the validity of evidence elsewhere.

References: [RFC 9110 conditional requests](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.1),
[NIST reference monitor](https://csrc.nist.gov/glossary/term/reference_monitor),
[AWS idempotent APIs](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/).
