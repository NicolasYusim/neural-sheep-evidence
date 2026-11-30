# Evidence-change and reuse load sweep

102 local cases; 2 repetitions/profile/mode; 400 operations/case.

| Profile | C work/task | C_cached work/task | D work/task | D vs cached |
|---|---:|---:|---:|---:|
| reference | 43.05 | 22.36 | 94.42 | +322.4% |
| claims-10 | 43.05 | 22.36 | 94.42 | +322.4% |
| claims-1000 | 43.05 | 22.36 | 94.42 | +322.4% |
| claims-10000 | 43.05 | 22.36 | 94.42 | +322.4% |
| depth-1 | 27.05 | 20.75 | 94.42 | +355.0% |
| depth-20 | 103.05 | 28.36 | 94.42 | +233.0% |
| depth-50 | 223.05 | 40.35 | 94.42 | +134.0% |
| change-0 | 43.00 | 19.00 | 16.00 | -15.8% |
| change-0.01 | 43.01 | 19.68 | 31.72 | +61.2% |
| change-0.1 | 43.10 | 25.70 | 172.85 | +572.4% |
| change-0.5 | 43.50 | 52.51 | 800.25 | +1424.1% |
| fanout-1 | 43.05 | 22.36 | 87.22 | +290.2% |
| fanout-100 | 43.05 | 22.36 | 166.43 | +644.5% |
| fanout-1000 | 43.05 | 22.36 | 886.42 | +3865.2% |
| workers-4 | 43.05 | 22.67 | 94.42 | +316.5% |
| workers-16 | 43.05 | 23.93 | 94.42 | +294.6% |
| workers-32 | 43.05 | 24.25 | 94.42 | +289.4% |

Lower work counts are not automatically lower wall-clock latency. See summary.csv for timings, RSS and database size.
No safety advantage is inferred from these all-admissible reuse workloads. Correctness is tested separately.

## Methodology

**scope:** Fresh subprocess per case; threads use separate connections to one local SQLite/WAL database. No remote resources or LLMs.

**claim_count:** Total claims include two policy claims and a dependency chain; excess claims are unrelated background. Shows registry size separately from dependency depth.

**fanout:** Configured number of initially outstanding permits plus permits created/consumed during operations. Historical consumed permits remain indexed and may generate review events.

**updates:** Alternate stale/active on one OR branch at deterministic batch barriers; the other branch stays valid. All operations remain admissible. Updates/operations equals requested rate after integer rounding.

**cache:** C_cached stores resolutions with a transactional, database-wide evidence epoch. Any evidence mutation invalidates the cache. Current metadata, resource, holds, expiry and freshness are still checked every execution.

**counter_cost:** Equal-weight instrumentation, NOT CPU or money. Workload cost excludes fixture setup; an additional column includes it. Cost of unrelated SQL is not exhaustively instrumented.

**memory:** Peak RSS in each fresh process, including setup and threads, from getrusage. Not incremental heap attribution; null if unsupported.

**latency:** p50/p95/p99 nearest-rank local samples including SQLite waits; updates occur between concurrent batches, not at the same time as resource commits.

**ttl:** Shared deterministic clock does not advance during load tests. Expiry and races belong to correctness scenarios/tests, avoiding load-dependent semantic differences.

**limits:** Finite OFAT profiles, not a full factorial experiment. No production scaling or causal confidence claim. Global-epoch cache may lose locality under irrelevant changes; stronger per-dependency cache designs remain possible.

