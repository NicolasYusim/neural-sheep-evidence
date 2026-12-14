# Justification Contract

**[Follow permit-41][case]** · [Run offline](#try-the-example) · [Compare five controllers][results] · [Watch the 20s film][film]

<a href="https://nicolasyusim.github.io/neural-sheep-evidence/#permit"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/media/cover.jpg"><img width="100%" src="docs/media/replay.webp" alt="Test passed. Permit revoked. A pixel sheep breaks into squares as permit-41 loses its authority."></picture></a>

**The test passed. Can the agent still deploy?** A rate limiter passed a test that sent just one request. Even with the limiter switched off, that test would have passed. What should happen to the permission it justified?

Justification Contract is a Python research prototype. It links an agent’s permission to specific revisions of the evidence behind it. A recorded result can remain part of the history after it loses its authority.

## The scenario

The prototype accompanies *Do Neural Networks Dream of Neural Sheep?* The story begins with a receipt saying a database write succeeded. The database still holds the old value. The deployment example lets you explore the same question about trust.

| Step | What changes | permit-41 |
| --- | --- | --- |
| 2 | The first test passes. The controller issues a permit. | Authorized |
| 3 | A second test checks excess requests. Only the original test passes on the disabled limiter. | Awaiting reassessment |
| 4–5 | The controller records the defect and blocks execution. | **Revoked** |
| 6 | The enabled limiter passes the corrected test. A new revision can support a new permit. | **Still revoked** |

[Explore all ten steps][record] · [Inspect the recorded JSON][json] · [Read the audit log][log]

Steps 7–10 follow a new operation whose acknowledgement is lost. Replaying the same operation returns the receipt. The resource records just one effect. Revoking evidence later cannot undo that effect.

## Try the example

From the repository root, run the demo with Python 3.11 or later. It uses the standard library and works offline.

```sh
cd justification-contract-prototype
python3 -m justification_contract demo --out out/demo
```

Look for `"old_permit_status": "revoked"` at steps **4 and 6** in `out/demo/demo.json`. Choose a fresh output directory for every run.

The repository contains intentionally public, test-only HMAC keys for reproducible experiments. Never use them in production or to protect real resources. See the [trust assumptions and limits][threat].

## What the experiments showed

**Controlled simulation.** Each mode faced 11 scripted scenarios repeated 20 times, giving 220 attempts per mode and 1,100 overall.

| Controller | Unsupported effects | Otherwise admissible tasks blocked |
| --- | ---: | ---: |
| A · Check at issuance | 80 | 0 |
| B · Recheck at execution | 0 | 20 |
| C · Short permits and rechecking | 0 | 40 |
| C_cached · Cached resolution | 0 | 40 |
| D · Indexed dependencies | 0 | 40 |

These are separate counters. Expiry and registry outages account for some blocked work. The comparison establishes no safety advantage for D over full revalidation. With stable evidence, D used fewer counted work units than C_cached, while C_cached had lower median authorisation latency in that run.

[Explore the comparison][results] · [Benchmark report][benchmark] · [Load measurements][loads] · [Findings][findings]

**Separate live-agent pilot.** All three modes completed their bounded tasks in 36 episodes, including the baseline. The resource recorded 66 deployment effects. No controller denied a request. Whether the extra check would have prevented an unsafe deployment remains open.

[Episode analysis][analysis] · [36 published episode copies][episodes] · [Publication scope][scope]

### Verify the published records

Run these commands from the same prototype directory. The offline verifier checks public copies and selected exports from 72 original databases. It cannot independently authenticate provider calls. The HTTP tests use local loopback connections.

```sh
python3 tools/verify_live_pilot.py
python3 -m unittest discover -s tests -v
```

[Prototype guide][guide] · [Validation record][validation] · [HTTP protocol report][http] · [MIT licence](LICENSE)

---

[Evidence-First AI][family] · [Films and captions][film] · [Download the media kit][kit]

[Original cover illustration](assets/neural-sheep.png) generated with OpenAI’s ChatGPT.

[case]: https://nicolasyusim.github.io/neural-sheep-evidence/#permit
[record]: https://nicolasyusim.github.io/neural-sheep-evidence/#record
[results]: https://nicolasyusim.github.io/neural-sheep-evidence/#results
[film]: https://nicolasyusim.github.io/neural-sheep-evidence/media.html
[kit]: https://nicolasyusim.github.io/neural-sheep-evidence/media/press.zip
[family]: https://nicolasyusim.github.io/Evidence-First-AI/#research
[json]: justification-contract-prototype/results/demo/demo.json
[log]: justification-contract-prototype/results/demo/audit.json
[threat]: justification-contract-prototype/docs/THREAT_MODEL.md
[benchmark]: justification-contract-prototype/results/benchmark/REPORT.md
[loads]: justification-contract-prototype/results/sweep/summary.csv
[findings]: justification-contract-prototype/results/FINDINGS.md
[analysis]: justification-contract-prototype/results/live-pilot/analysis/REPORT.md
[episodes]: justification-contract-prototype/results/live-pilot/episodes/
[scope]: justification-contract-prototype/results/live-pilot/README.md
[guide]: justification-contract-prototype/README.md
[validation]: justification-contract-prototype/results/VALIDATION.md
[http]: justification-contract-prototype/results/network/REPORT.md
