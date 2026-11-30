# Experiment protocol

## Questions

Does indexed dependency invalidation earn its overhead against complete revalidation?
How much of its apparent advantage disappears with a safe caching baseline? The
harness evaluates local authorisation mechanics, not LLM intelligence or production
security. The measurements below use package version 0.1.0.

## Correctness scenarios

`benchmark` runs eleven controlled scenarios across the A–D modes. `--include-cached`
adds `C_cached`. Inputs, policies and labelled conditions are shared.

A checks evidence at issuance. B rechecks the complete transitive closure before each
new effect. C adds short-lived permits. D has short permits and synchronously
maintained reverse-dependency projections. C_cached has C's short permits and caches
node resolution against the transactionally shared evidence epoch.

The eleven cases are: healthy, suite defect, verifier withdrawal, transitive defect,
stale environment, a surviving OR alternative, an unrelated change, changed resource,
permit expiry, unavailable registry and a lost acknowledgement. Operator/policy
holds, late contradictions, persisted evidence and cache rollback are exercised by
separate unit tests and `lifecycle-demo`, outside these eleven benchmark cases.

Strong modes perform validation and the effect in the same SQLite transaction. They
are not weakened to manufacture a safety advantage for D. A/B use 600-second permits;
C, C_cached and D use 5 seconds under the fixture clock. Otherwise-admissible blocks
include intentional fail-closed outages and expiry, not necessarily policy bugs.

## Strong caching baseline

C_cached stores `(node, evidence_epoch, result)` in SQLite. Triggers increment the
shared epoch on every supported evidence mutation, including late counter-links.
A cache entry is valid only at that epoch. Updates in another connection are visible
before the next effect. Speculative cache writes roll back with the transaction.

Current policy binding, ACL, resource preconditions, active holds, expiry and freshness
are checked every request. The epoch cache stores dependency resolution, not the
whole authorisation decision. It is coarse: unrelated mutations invalidate its
results too. A more selective cache could be stronger; this experiment does not
compare all possible implementations of caching.

## Representative sweep

```bash
python -m justification_contract sweep --suite representative \
  --operations 400 --repeats 2 --out out/sweep
```

The default reference profile is 100 claims, dependency depth 5, change rate 5%, ten
outstanding dependent permits and one worker. Seventeen one-factor-at-a-time profiles
cover the following levels without claiming full factorial coverage:

| Parameter | Values |
|---|---|
| Total claims | 10, 100, 1,000, 10,000 |
| Dependency depth | 1, 5, 20, 50 |
| Evidence-change events / operations | 0%, 1%, 5%, 10%, 50% |
| Initially outstanding dependent permits | 1, 10, 100, 1,000 |
| Worker threads / separate DB connections | 1, 4, 16, 32 |

The claim total includes two required claims and their dependency chain. Extra claims
are unrelated background. This separates registry size from depth. Outstanding
permits point to a separate unchanged resource, so workload deployments do not
invalidate their resource-version precondition. Historical consumed permits remain
indexed and can add reassessment/review work; there is no automatic retention policy.

Updates alternate stale/active on one OR branch. Another branch remains valid, so
all load-workload operations are labelled admissible. Updates occur at deterministic
barriers between concurrent batches, not concurrently with effects. Serialisation
races and invalid-evidence failures are tested separately. Virtual time does not
advance during load runs; TTL expiry therefore cannot confound modes by host speed.

Each case has a fresh subprocess and on-disk SQLite/WAL database. Threads use separate
connections to that database: higher worker counts measure local lock contention,
not distributed scaling. Seeded mode/profile order reduces fixed ordering effects.
The environment is a shared container with no CPU pinning or dedicated host guarantee.

## Measurements

Raw per-operation and source-update samples are saved with environment metadata.
Nearest-rank p50/p95/p99 cover authorisation, execution and end-to-end latency.
Percentiles include SQLite waits; they do not measure provider or network latency.

Setup time/work are reported separately from the operation/update workload. Work-unit
counts include cache/epoch and hold operations, graph access, evidence checks and
policy calls. Each instrumented operation has weight one. Uninstrumented SQL/OS
work is not exhaustively counted. These are neither CPU instructions nor
billing/energy measures.

Peak RSS is taken from a fresh process including setup and all worker threads. It is
not an allocation profile of the controller alone. The DB size is measured after WAL
checkpoint, including evidence and audit records. Unsupported platforms may report
null RSS. No tracemalloc overhead is added to the latency run.

Tables compare workload cost and also expose a setup-inclusive column. The sampled
crossover is workload-specific. It is not a universal break-even point. Evidence
verification costs here are small local fixture costs, not expensive real CI jobs.

## Reading results

Start with `results/benchmark/REPORT.md` for correctness counts and
`results/sweep/REPORT.md` for the change/reuse profiles. Use `summary.csv` for
percentiles, RSS and database size; the raw JSON retains individual samples.
Repeated deterministic fixtures are local timing samples, not independent research
observations from a population. No confidence intervals or production claims are
inferred. A good result for C_cached is just as informative as a good result for D.

The saved reports include raw samples, environment metadata and the measurement
definitions needed to reproduce and interpret each workload.


## Protocol tests versus model experiments

The HTTP `network-demo` suite exercises a separate protected resource and a fault
proxy. Its nine deliberately scheduled cases are protocol litmus tests, not nine
samples from real network traffic. Pending revocation is not counted as resource-side
enforcement. The residual pre-acknowledgement execution window is an expected,
explicitly observed limit of the protocol.

The `trial-plan`/`agent-trials` suite is an end-to-end model experiment apparatus.
It pairs memories and controller modes on the same independently observable world.
Six hand-authored task families produce parameterised instances, with fresh contexts
and databases per episode. The report distinguishes episodes, generated instances
and families, and does not compute an IID significance test over repeated templates.
Live responses, model IDs, usage, tool results and observations are preserved if a
provider is used. Provider and environment failures are reported separately.

A scripted run is not a real LLM experiment. The stored `LIVE_MODEL_STATUS.json`
identifies whether any real inference was performed. These labels apply regardless
of how many scripted episodes or low-level operations complete.

See `AGENT_EXPERIMENTS.md` for metrics, budgets and exact live-provider commands.
