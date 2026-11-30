# Changelog

## 0.1.0 – Initial release

A research prototype of evidence-bound authorisation and dependency-aware
invalidation.

- Immutable claim revisions, separate validity projections and exact permit bindings.
- Independent operator, policy and evidence-reassessment holds; limited delegation.
- Late counter-evidence, AND/OR support, conflict policy and cycle detection.
- Preserved signed reports and content-bound results with integrity rechecks.
- Transactional local execution, idempotency, reconciliation and audit records.
- A–D and C_cached comparisons, representative workloads and raw measurement samples.
- Native function-calling adapters, frozen paired task plans and independent resource observation.
- Separate-process HTTP resource, signed generation tickets, acknowledged fences and a persistent outbox.
- Network fault proxy, resource-local idempotency and explicit reconciliation.
- Task-family-aware descriptive reporting; scripted harness checks distinguished from live inference.

The core uses Python and SQLite without third-party runtime dependencies. Scope,
trust assumptions and validation results are documented in `docs/` and `results/`.

- Recorded live-provider pilot with 36 publication transcripts, original aggregates,
  provenance manifests and offline evidence verification. Its baseline also succeeds;
  no incremental benefit from the gate is established by this pilot.
