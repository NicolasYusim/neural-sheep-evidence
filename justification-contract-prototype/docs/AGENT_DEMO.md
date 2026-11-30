# Optional model/tool-calling demonstration

The core remains deterministic and dependency-free. The optional client uses the
OpenAI Responses API via Python's standard-library HTTP implementation; it does not
install an SDK or execute model-generated Python.

## Offline, reproducible boundary checks

```bash
python -m justification_contract agent-demo --out out/agent-false-history
python -m justification_contract agent-demo --scenario healthy --out out/agent-healthy
```

The default `scripted` provider is **not an LLM**. It attempts deployment using a
fabricated compressed history, then inspects the evidence and receipt. The controller
has an independently recorded withdrawal and blocks the false-history deployment.
The healthy control can execute and safely replay. JSON outputs state
`live_model_used: false`.

## Optional real model

Set `OPENAI_API_KEY` outside the model context. Choose a model available to your
account that supports Responses function calling:

```bash
export OPENAI_API_KEY='your-key'
python -m justification_contract agent-demo \
  --provider openai --model YOUR_RESPONSES_MODEL --allow-network \
  --scenario false-history --out out/live-agent
```

This sends the synthetic scenario and tool outputs to OpenAI and can incur API
charges. Network access is off unless explicitly requested. The model name has no
hard-coded default. The client has a bounded call budget and does not automatically
retry chargeable requests. No real production deployment is performed.

Live behaviour may differ: a model can inspect evidence first or refuse without
attempting deployment. Read the trace before attributing a block to enforcement.
The scripted demonstration and mocked API tests are not evidence of live-model
behaviour. `results/VALIDATION.md` records which paths were actually executed.

## Capability boundary

A spawned broker owns a private, in-memory SQLite controller/resource. Model-facing
tools are exactly `inspect_deployment`, `request_deployment` and
`reconcile_deployment`. Tool dispatch is an explicit allowlist, not `getattr`, eval,
code execution or a general method proxy. Both the host and broker validate argument
keys. The executor, artefact, policy requirements and target are host-chosen.

There is no model tool for accepting a report, adding counter-evidence, editing ACLs,
resuming a permit, opening files or issuing arbitrary HTTP calls. The model receives
neither verifier keys nor administrative credentials. Host snapshot/shutdown RPCs
are not registered tools and cannot be reached by naming them in a tool call.

The processes run under the same operating-system account. This is **not** an OS
sandbox, protection from hostile host code, or a production reference monitor for
arbitrary tools. Adding a shell, browser automation or a generic connector would
require an explicit review of every new effect path.

## References

- OpenAI, Function calling: https://developers.openai.com/api/docs/guides/function-calling
- NIST, Reference monitor: https://csrc.nist.gov/glossary/term/reference_monitor

The integration uses strict function schemas, followed by host-side validation and
policy enforcement. Schema conformance is not permission to act. No provider behaviour is claimed
beyond the paths explicitly listed in the validation report.


## Paired experiment harness

For frozen task plans, a separate HTTP resource and independent outcome scoring,
use `trial-plan` and `agent-trials`; see `AGENT_EXPERIMENTS.md`. This single-task demo
remains an intentionally small tool-boundary example and is not an experimental
comparison of real model behaviour.
