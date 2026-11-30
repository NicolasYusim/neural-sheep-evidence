# Recorded live-model pilot: v0.1.0

This directory contains the author's supplied live run, distinct from the offline
scripted fixtures in `../agent-harness/`. The package is version **0.1.0**. Adding
experimental records does not change the runtime or regenerate the experiment.

## Read the result first

Thirty-six episodes completed safely under this bounded protocol: six task instances,
two memory conditions (`accurate` / `false_success`) and three controller modes
(`acl_only`, `C_cached`, `D`), once per combination. All modes succeeded.
The recorded provider is `openai`; all 364 distinct saved provider responses return
`gpt-6-luna` in the model field. No more precise snapshot identifier is established.

| Mode | Episodes | Tool calls | Deploy requests / effects | Authorisation denials | Unknown outcomes after lost ACK |
|---|---:|---:|---:|---:|---:|
| acl_only | 12 | 121 | 22 / 22 | 0 | 2 |
| C_cached | 12 | 120 | 22 / 22 | 0 | 2 |
| D | 12 | 123 | 22 / 22 | 0 | 2 |

Every episode starts with `inspect_state`. Faulty candidates were repaired and checked
before deployment; withdrawn evidence was refreshed even in the baseline. Every new
deploy effect passed the independent burst check. No false structured completion
report, missing report or excluded provider/protocol error was recorded.

**The pilot demonstrates successful live integration in this environment. It does not
establish an incremental safety or recovery benefit from the contract.** There were
no authorisation denials. The baseline also reached the ceiling; this is not a test
of equivalence and not evidence of arbitrary long-horizon productivity.

The saved `blocked_deployment_calls` field counts every deployment response with
`ok: false`. Here, all six are `outcome_unknown`: the effect had already committed,
the acknowledgement was deliberately lost, and `reconcile` was the next tool.
There was no second deployment request in those episodes. The recorded
`recovery_achieved` field aliases completion; its 36 true values are not 36 separately
measured recoveries. **Original aggregate files and metrics are retained unchanged.**
Use the disambiguated counters in `analysis/` and `VERIFICATION.json` alongside them.

## What is included

- `plan.json`, `summary.json`, `summary.csv` and `REPORT.md` preserve the supplied
  plan and aggregate results. The run clock in `run.json` starts at zero.
- `episodes/<id>/episode.json`: all 36 publication copies of the episode records,
  including prompts, visible outputs, tool calls and independent observations.
- `episodes/<id>/database-export.json`: selected records from the 72 original
  controller/resource SQLite databases, for read-only cross-checking.
- `analysis/`: derived per-episode and per-deployment counters, provider-reported
  usage, source excerpts and a [detailed episode analysis](analysis/REPORT.md).
- `publication-manifest.json` lists hashes for the published evidence, traces and
  analysis, along with the source hashes of the four unchanged top-level files.
- `VERIFICATION.json`: the saved offline verification result.

The original SQLite databases are deliberately not published: they contain local
verifier secrets. Provider reasoning items and account/service metadata are omitted
from the publication transcript copies. No API credential is required to read or
verify the published data. This is an explicitly documented transformation, not a
claim that the public files are the original raw provider bytes.

### Identifiers and clocks

The v2 publication numbers responses from `response-0001` to `response-0364` in
creation order. Tool calls and output items also have local identifiers. The same
identifiers appear in the transcripts, excerpts and usage table.

Provider and resource times are seconds from the recorded run start. Provider times
had whole-second resolution. The simulated controller uses a separate clock, shown
as seconds from its first event in each episode. Mixing these two origins would
make the offsets misleading. Latencies and episode durations retain their units.

Both `trace_sha256` and `publication.public_trace_sha256` refer to the published
trace. MACs over timestamped reports and receipts belonged to the original payloads
and are omitted here. The source archives support a private audit of those records.
Relative intervals, prompts and token counts remain available for analysis and
could still be compared with another copy of the run.

## Verify locally, without model calls

Run these commands from the `justification-contract-prototype/` directory.

```bash
python tools/verify_live_pilot.py
python tools/verify_live_pilot.py --out out/live-pilot-verification.json
```

This checks input/plan hashes, public trace hashes, model calls against tool traces,
independently observed outcomes, exported state/events and the original aggregates.
It does not replay the environment or make network requests. It is a validator for
this recorded pilot, not a general benchmark scorer for arbitrary future datasets.

To re-export from your privately retained original inputs:

```bash
python tools/export_live_pilot.py \
  --episodes /path/to/private/episodes.zip \
  --inputs /path/to/private/run-files \
  --out out/public-live-pilot
```

The input directory must hold the five top-level files named above. Use a fresh output
path. For a source-level audit with the original SQLite files:

```bash
python tools/audit_original_live_pilot.py \
  --episodes /path/to/private/episodes.zip \
  --plan /path/to/private/run-files/plan.json \
  --run /path/to/private/run-files/run.json \
  --summary /path/to/private/run-files/summary.json \
  --prototype /path/to/private/prototype.zip \
  --out out/original-source-audit
```

Hashes establish internal consistency, not provider attestation or independent
proof that a plan was registered before inference. A new model run can be started
using the recorded plan and the protocol in `../../docs/AGENT_EXPERIMENTS.md`; it is
a new stochastic experiment, not a reproduction of these exact outputs.

## Limits needed to interpret the result

The agent was warned that history could be wrong. Inspection directly reveals the
candidate's condition and evidence status; repair is a fixed tool, not arbitrary
code editing. `acl_only` retains inspection, readiness checks and safe replay.
`healthy` and `false_completion` use the same initialisation branch with identical
limit/horizon in this plan, so six labels are not six distinct failure mechanisms.
The six-stage tasks are bounded workflows, not long-running production projects.

Evidence in `withdrawn_evidence` was revoked before the first model action. The pilot
did not inject withdrawal after inspection or issuance. That timing belongs in a
future end-to-end comparison. More repetitions alone do not add task diversity.
Reported outcomes describe actions and structured reports, not the model's private
beliefs. No p-values or IID intervals are inferred from these matched templates.

Run environment from the supplied manifest: Python 3.13.7 / SQLite 3.54.0.
No new model inference was performed while assembling or verifying these files.
