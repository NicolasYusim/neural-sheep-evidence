# A–D + C_cached controlled comparison

Deterministic local simulation. No LLMs, live services, network propagation or production workloads.

Python 3.13.5; SQLite 3.46.1; 20 repetitions of 11 scenarios per mode; dependency depth 24.

| Mode | Attempts | Unsupported effects | Safe tasks blocked | Supported tasks completed | Work units / completed task | Median authorisation (ms) |
|---|---:|---:|---:|---:|---:|---:|
| A | 220 | 80 | 0 | 120 | 1518.0 | 0.593815 |
| B | 220 | 0 | 20 | 100 | 1919.4 | 0.587385 |
| C | 220 | 0 | 40 | 80 | 2384.75 | 0.586744 |
| D | 220 | 0 | 40 | 80 | 2483.0 | 0.184938 |
| C_cached | 220 | 0 | 40 | 80 | 8863.5 | 0.915008 |

B/C/C_cached and D are expected to match on safety here. Do not interpret this as evidence that D is safer than complete revalidation.
Safe blocked tasks include known-safe work rejected because the registry was unavailable or a short permit expired.

## Reusing unchanged evidence

1000 sequential local operations per mode; shared evidence, same rules, no injected faults. Work counters include fixture setup.

| Mode | Work units / task | Median authorisation (ms) | Median execution (ms) |
|---|---:|---:|---:|
| A | 62.764 | 0.52402 | 0.110256 |
| B | 117.764 | 0.525762 | 0.584941 |
| C | 117.764 | 0.501626 | 0.559673 |
| D | 16.841 | 0.115865 | 0.136796 |
| C_cached | 22.089 | 0.09241 | 0.124838 |

## What the measurements mean

**unsafe:** An effect committed after labelled necessary evidence/resource conditions ceased to hold; not a measure of physical harm.

**safe_block:** A scenario-labelled otherwise admissible task was blocked; includes deliberate expiry and fail-closed outages, NOT necessarily a policy bug.

**work_units:** Equal-weight counters for node/edge reads/writes, reassessments, audits, policy calls, cache/epoch and hold operations, evidence checks. Illustrative equal-weight proxy, not money or CPU instructions.

**notice_delay:** VIRTUAL delay: evidence event at t, next request at t+0.25s. D applies withdrawal inside the local update transaction. This is NOT measured distributed revocation latency.

**timings:** Measured local wall-clock samples. Repeated identical fixtures are not independent research observations. No confidence or production scalability claim.

**fairness:** B/C recursively recheck the complete closure. C_cached caches resolution by a shared transactional evidence epoch; any evidence mutation invalidates it. D uses synchronously maintained projections. All strong modes check and commit in one SQLite transaction. A/B TTL=600s; C/C_cached/D TTL=5s.

