# Justification Contract

An executable companion to *Do Neural Networks Dream of Neural Sheep?*

A controller binds permissions to exact claim revisions and revisits them when their
supporting evidence changes. Verification history, current validity, permission and
execution are separate records.

**v0.1.0 – initial release.** This is a research prototype with a deterministic core,
a resource-bound HTTP laboratory and a paired model experiment harness, not a production
authorisation service. Its trust assumptions and limits are documented in the
[threat model](docs/THREAT_MODEL.md).

## Run locally

Run the commands in this guide from the `justification-contract-prototype/` directory.

Python 3.11+. No third-party runtime dependencies, API keys or external network
access are needed for the core, tests, scripted demo or benchmarks. The HTTP
laboratory and its tests bind loopback sockets on the local machine.

```bash
python -m justification_contract --version
python -m unittest discover -s tests -v
python -m justification_contract demo --out out/demo
python -m justification_contract lifecycle-demo --out out/lifecycle
python -m justification_contract agent-demo --out out/agent-scripted
```

The deployment demo refuses to overwrite an existing `demo.sqlite`. Use a fresh
folder for each run. Installation is optional: `python -m pip install --no-deps .`
installs the package from the project directory. A prebuilt wheel can also be
installed with `python -m pip install --no-deps PATH_TO_WHEEL`.

## Independent holds and changing evidence

`operator_hold`, `evidence_reassessment` and `policy_hold` are independent entries.
Automatic reassessment cannot remove manual or policy blockers. All applicable
holds must be cleared before new execution.

Late counter-evidence can challenge an existing exact revision without modifying
its signed report. The explicit conflict policy either suspends or revokes dependent
permits. Counter-evidence withdrawal does not clear unrelated holds. Cycle checks
and affected-subgraph ordering handle links from newer reports to older claims.

The evidence registry preserves the original signed report and raw JSON test results,
with a content hash and procedure version. Authenticity and integrity can be rechecked:

```bash
python -m justification_contract evidence out/demo/demo.sqlite run-claim-184-1
python -m justification_contract evidence out/demo/demo.sqlite run-claim-184-1 --verify
```

A valid HMAC does not imply current verifier trust or semantic truth. Attestation-only
records are explicitly distinguished from content-bound evidence.

## Running example

```text
test-suite-v3 → test-run → claim-184@1 → permit-41
```

A small local limiter test exposes a defective procedure. Withdrawing its basis
leaves the historical verification intact but revokes its current use. A new test
creates revision 2 and requires a new permit. A lost acknowledgement is then
reconciled and replayed without a second resource change. Outcome verification is a
separate claim. Post-execution withdrawal records a requirement to assess the
consequences, not an undo.

`lifecycle-demo` exercises independent operator/policy holds, a later counterexperiment
and scoped explicit releases. Saved transcripts and audit files are listed in the
[validation record](results/VALIDATION.md).

## Comparisons and workloads

```bash
python -m justification_contract benchmark --include-cached \
  --repeats 20 --depth 24 --reuse 1000 --out out/benchmark

python -m justification_contract sweep --suite smoke \
  --operations 40 --repeats 1 --out out/smoke

python -m justification_contract sweep --suite representative \
  --operations 400 --repeats 2 --out out/sweep
```

A checks evidence at issue time. B revalidates the complete closure before execution.
C adds short permits. D uses a reverse dependency index. C_cached adds a transactional
registry-generation cache to C without a reverse index. Every strong mode retains
execution-time checks for scope, holds, resource state and deadlines.

The representative sweep contains 17 one-factor-at-a-time profiles across 10–10,000
claims, depths 1–50, update rates 0–50%, fan-outs 1–1,000 and 1–32 worker threads.
Workers use separate connections to one SQLite database. Raw samples include
p50/p95/p99 latency, peak process RSS and checkpointed database size.

The stored runs show a workload-dependent trade-off, not universal superiority of D.
See the [scenario report](results/benchmark/REPORT.md), [load sweep](results/sweep/REPORT.md)
and [interpretation](results/FINDINGS.md). Work units are an illustrative equal-weight
counter, not money or CPU instructions. Full measurement definitions are in the
[experiment protocol](docs/EXPERIMENTS.md).

## End-to-end agent experiments

A hashed task plan pairs accurate and false histories against ACL/readiness-only,
transactionally cached evidence checks and dependency-aware invalidation. A separate
resource observer scores actual effects and structured completion reports. Tasks
include repair and bounded multi-stage work. No model-generated code is executed.

```bash
python -m justification_contract trial-plan --suite smoke --out out/plan.json
python -m justification_contract agent-trials --plan out/plan.json \
  --provider scripted --max-provider-calls 200 --out out/harness-check
```

The scripted driver is a plumbing check, not a real LLM. To run a real model:

```bash
export OPENAI_API_KEY='your-own-key'
python -m justification_contract agent-trials --plan out/plan.json \
  --provider openai --model YOUR_FUNCTION_CALLING_MODEL --allow-network \
  --max-provider-calls 200 --out out/live-model
```

A `local-chat` adapter also supports an explicitly configured loopback model server.
No model weights are bundled and no network access is implicit. Live calls may incur
charges. [AGENT_EXPERIMENTS](docs/AGENT_EXPERIMENTS.md) defines pairing, metrics,
provider budgets, traces and statistical units. Check the actual run status in
[validation](results/VALIDATION.md); an implemented adapter is not a measured LLM result.
The smaller `agent-demo` command remains available; see [AGENT_DEMO](docs/AGENT_DEMO.md).

## Recorded live-model pilot

The release includes a supplied live run, distinct from the scripted harness: **36
recorded episodes**, with `gpt-6-luna` returned in all 364 saved provider responses.
All three modes completed their 12 episodes safely under the protocol's resource
checks. There were **zero authorisation denials** and six lost acknowledgements after
committed effects. This ceiling result does not establish a benefit over the baseline.

[Results and limitations](results/live-pilot/README.md) ·
[Original aggregate report](results/live-pilot/REPORT.md) ·
[All 36 publication transcripts](results/live-pilot/episodes/) ·
[Detailed episode analysis](results/live-pilot/analysis/REPORT.md)

```bash
python tools/verify_live_pilot.py
```

The command verifies the included records offline without model calls. Public copies
exclude provider reasoning payloads and private database secrets; provenance and
redaction are documented in the pilot directory. Runtime version remains **0.1.0**.

## Resource-side execution over HTTP

```bash
python -m justification_contract network-demo --out out/network
```

The controller and protected service have different database files and processes.
A real HTTP fault proxy exercises partitions, delayed arrivals and lost replies.
Signed generation-bound tickets are checked at the resource together with local
compare-and-set and idempotency. A durable outbox distinguishes pending withdrawal
from a fence actually acknowledged by the resource. Existing tickets can remain
usable during the explicitly demonstrated pre-acknowledgement window.

See [REMOTE_EXECUTION](docs/REMOTE_EXECUTION.md) for exact guarantees and limitations.
This requires a cooperating resource; it does not add atomicity to an arbitrary API.

## Guarantees and limits

The local core adapter shares a transaction with the evidence registry. The
HTTP adapter has only resource-local atomicity: fencing, resource state and receipts
share a transaction at the service. Pending revocation is not instantly effective
across a disconnected link. The resource stops accepting old work when its fence
advances or its bounded lease expires, under stated clock assumptions.

No distributed consensus, cloud deployment, production IAM or general multi-agent
budget broker is included. Delegation hands off the same one-effect operation only.
The HTTP laboratory uses loopback and fresh test credentials, not hardened transport.

The host process, operator and policy owner remain trusted. Demo HMAC secrets are
public fixtures. SQL immutability triggers do not protect against the database owner.
A missing policy obligation is still a missing obligation.

Further documentation: [architecture](docs/ARCHITECTURE.md),
[threat model](docs/THREAT_MODEL.md), [experiment protocol](docs/EXPERIMENTS.md)
and [release notes](CHANGELOG.md).
