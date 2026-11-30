# Validation record: v0.1.0

## Actually executed

- Source tree: **145/145 tests passed** on Python 3.13.5 / SQLite 3.46.1.
- Nine real-loopback-HTTP protocol scenarios passed with a protected resource and
  fault proxy in separate processes. Controller and resource use different databases.
- A persistent pending fence was recovered after closing and reopening the controller
  database. Resource restart preserved receipts and fences, but did not preserve leases.
- Concurrent retries committed one resource effect. A resource-side fence rejected a
  delayed old-generation request. Lost execution acknowledgements were reconciled.
- The pre-acknowledgement revocation window was explicitly reproduced: one old ticket
  committed before the resource learnt about the withdrawal. This is a documented
  limitation, not a passing claim of instantaneous revocation.
- Frozen representative paired plan: **36 scripted episodes**, comprising six task
  instances from six hand-authored families, two memory conditions and three modes.
  All runs were completed and recorded. These were harness checks, not LLM inference.
- The scripted harness exercised actual staging repairs, signed verification results,
  bounded multi-stage work and an independent read-only resource observer.
- Native Responses and local chat-completions payload handling were tested using mocks.
  Credentials were absent from model prompts and recorded transcripts.

Installed wheel: **145/145 tests passed**, imported from an isolated target directory
outside the source tree. Extracted archive: **145/145 tests passed**; its log is recorded in
`ARCHIVE_TEST_REPORT.txt`. Only the Python/SQLite versions above were run here;
the CI matrix is not evidence of cross-platform validation.

## Saved controller measurements

The deterministic comparison contains 20 repetitions of 11 scenarios across five
modes: 1,100 attempts, **not** 1,100 independently sampled agent tasks. The saved
controller workload suite includes 102 cases across 17 profiles and 40,800 operations.
They remain implementation measurements, not production scalability or statistical
significance claims. Their raw timings and work counters are preserved.

## Live pilot and limits of what is established

A supplied live-provider pilot is recorded in `live-pilot/`, separately from the
scripted fixtures above. Its manifest identifies Python 3.13.7 / SQLite 3.54.0;
36 episodes and 364 provider responses were checked offline. All three modes
completed the recorded tasks; no authorisation denial occurred. The six unknown
outcomes were deliberately lost acknowledgements after committed effects.

This establishes neither an incremental evidence-gate benefit nor independent
provider attestation. The six labelled families do not represent six independent
failure mechanisms; no dynamic post-inspection revocation was injected. No new
model call was made during publication verification. See `live-pilot/README.md`
and `live-pilot/VERIFICATION.json` for provenance and exactly reproducible checks.

The resource laboratory is an actual HTTP boundary on one host, not a cloud service
or a multi-host deployment. Cross-host clocks, authority failover, network propagation
SLAs, consensus and production IAM remain untested/unimplemented. No OS-level agent
sandbox or full security audit is claimed. Source/target host processes are trusted.

The known six-family synthetic task distribution does not justify a population-level
claim about long-running agents. The reports separate episodes, instances and task
families and provide descriptive paired results without IID confidence intervals.

## Evidence

- `TEST_REPORT.txt`, `INSTALLED_WHEEL_TEST_REPORT.txt`, `ARCHIVE_TEST_REPORT.txt`.
- `network/REPORT.md` and per-scenario JSON: signed tickets/receipts, resource events,
  pending/acknowledged fences and observed effects. Fresh transport keys are not saved.
- The [scripted harness report](agent-harness/REPORT.md) links to the plan, run
  record and summary for all 36 scripted episodes. It includes the command to run
  the same plan locally. The summary is also available as [CSV](agent-harness/summary.csv).
- `benchmark/`, `sweep/`, `FINDINGS.md`: local controller comparisons and limitations.
- `LIVE_MODEL_STATUS.json`: recorded live-model status and limits of interpretation.
- `live-pilot/`: supplied plan/run/summary inputs, 36 public episode copies, selected
  database exports and derived analysis. Private raw databases are not included here.


## Publication package verification

The supplied runtime/test sources remain unchanged. An offline source test run passed
**145/145** on Python 3.13.5 / SQLite 3.46.1 (`PUBLICATION_TEST_REPORT.txt`).
All 36 public episode copies and their selected exports from 72 source databases
passed `tools/verify_live_pilot.py`. Deliberate edits to a disposable aggregate and
a transcript were rejected. No new model calls were made. Packaging checks are in
`live-pilot/PACKAGING_CHECKS.json`; this is not a full security audit.
