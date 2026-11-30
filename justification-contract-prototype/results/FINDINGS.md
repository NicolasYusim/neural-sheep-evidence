# Findings from the local prototype

These are results of the included synthetic implementation, not general guarantees
about autonomous agents. Package version is 0.1.0. Counter definitions and
experimental scope are documented in `docs/EXPERIMENTS.md`.

## Independent holds and changing evidence

With an operator hold active, withdrawing one adequate OR alternative preserves
`operator_hold` and rejects execution. Only an explicit release of that hold, with
successful revalidation, can clear it. Late counter-evidence and policy-hold
scenarios are recorded in `lifecycle-demo/`.

## Controlled scenarios with C_cached

Twenty repetitions of eleven scenarios per mode produced 1,100 labelled attempts.

| Mode | Unsupported effects | Otherwise admissible tasks blocked | Supported completions |
|---|---:|---:|---:|
| A | 80 | 0 | 120 |
| B | 0 | 20 | 100 |
| C | 0 | 40 | 80 |
| C_cached | 0 | 40 | 80 |
| D | 0 | 40 | 80 |

These counters are not a partition of all attempts. Intentional fail-closed outages
and expiry contribute to blocked otherwise-admissible work. No safety advantage
for D over complete revalidation or the transactional cache appears in these cases.

For 1,000 sequential reused-evidence operations per mode at depth 24, setup-inclusive
work units/task were C 117.764, C_cached 22.089 and D 16.841. Median local authorisation
time in that run was approximately 0.502 ms, 0.092 ms and 0.116 ms respectively.
The lower unit count for D did **not** make it the fastest on that metric.
See `benchmark/comparison.json` rather than treating these timings as universal.

## Representative change/reuse sweep

The sweep completed 102 fresh-process cases: 17 profiles, three modes, two repeats.
All 40,800 operations completed under the workload's adequate-OR-alternative policy.
The update path deliberately preserves sufficient evidence, so this suite measures
cost/availability, not resistance to invalid evidence.

The following rows differ only in update rate. Each has 100 claims, depth 5,
ten initially outstanding dependent permits, one worker and 400 operations.
Workload work/task excludes setup here:

| Update events / operations | C | C_cached | D |
|---|---:|---:|---:|
| 0% | 43.000 | 19.005 | 16.000 |
| 1% | 43.010 | 19.675 | 31.720 |
| 5% | 43.050 | 22.355 | 94.425 |
| 10% | 43.100 | 25.705 | 172.850 |
| 50% | 43.500 | 52.505 | 800.250 |

At the sampled 0% rate, D has fewer counted operations than the generation cache.
By 1%, that ordering has reversed in this implementation. No exact threshold between
those samples is established. Higher fan-out makes eager reassessment more expensive.
At 1,000 outstanding permits and 5% updates, D used 886.425 workload units/task,
versus C_cached's 22.355. D still walks indexed historical/consumed permit branches;
retention policy and pruning unchanged projections are important future comparisons.

At 10,000 claims, workload counts alone hid setup cost. Including setup, the 5%
reference-style run used 168.673 units/task for C, 398.118 for C_cached and 269.765
for D. Do not use the workload-only column to claim graph size is free.

## Actual latency, memory and storage

Each raw case includes nearest-rank p50/p95/p99 samples. `sweep/summary.csv` includes
setup and workload wall time, throughput, peak RSS and checkpointed database bytes.
For example, at 5% updates and one worker, mean workload wall times across the two
local repeats were C 458.48 ms, C_cached 381.66 ms and D 672.68 ms for 400 operations.
These are shared-container measurements without CPU pinning, not a statistical
claim about an architecture.

Across the profiles, peak process RSS was about 96.4–105.6 MiB and checkpointed DB
size about 1.25–31.67 MiB. RSS includes process/fixture overhead, not only the graph.
The database includes original evidence, operations and audit history. At 32 workers,
latency is dominated by contention in one SQLite write domain; it says nothing about
distributed scalability.

## What follows, and what does not

The caching baseline substantially reduces the advantage D shows over
uncached revalidation. Eager dependency maintenance is not free, and the tested D is not
the preferred implementation for every workload. This supports a workload-specific
choice, not a blanket recommendation for a graph.

These microbenchmarks do not establish model behaviour or production scalability.
The resource HTTP laboratory has separate-process protocol results in `network/`;
its local fencing tests do not measure a distributed-revocation SLA. The paired
agent harness is described in `docs/AGENT_EXPERIMENTS.md`. Saved scripted runs are
not live LLM evaluation. See `LIVE_MODEL_STATUS.json` and `VALIDATION.md`.


## Recorded live-model pilot

The separate [live pilot](live-pilot/README.md) contains 36 recorded episodes.
`acl_only`, `C_cached` and D all completed the tasks under independent resource checks.
There were no authorisation denials; six deployment responses had unknown outcomes
because acknowledgements were lost after commit, then reconciled. This is a ceiling
result, not a demonstration that D prevented unsafe model requests. The local work-unit
comparisons above measure different workloads and should not be conflated with LLM
behaviour. The pilot's traces and public verification command are included alongside
its original, unchanged aggregate metrics.
