# Justification Contract

![Do Neural Networks Dream of Neural Sheep? A white pixel-art sheep dissolves into blue squares.](assets/neural-sheep.png)

*Illustration generated with OpenAI’s ChatGPT.*

Justification Contract is a Python research prototype for deciding when an AI agent may deploy. Each permit points back to the exact evidence that justified it. If someone discovers a flaw in a test, the controller can find the permits that relied on it and reassess whether they still hold.

## The article

*Do Neural Networks Dream of Neural Sheep?* opens with an agent reading a receipt that says a database write succeeded. The database still holds the old value. What should the agent be allowed to do next?

The article follows that question through a deployment. A rate limiter passes its test and the agent gets a permit to release. Then someone notices that the test only sent one request. It would have passed even with the limiter switched off. In the prototype, recording that defect revokes the permit. The original result stays on record. Passing a corrected test gives the agent grounds to request a new permit.

## Try the example

From the repository root, run the demo with Python 3.11 or later. It uses the standard library and runs offline.

This repository contains intentionally public, test-only HMAC keys for reproducible local experiments. They must not be used in production or to protect real resources.

```sh
cd justification-contract-prototype
python3 -m justification_contract demo --out out/demo
```

Follow `permit-41` through the [recorded run](justification-contract-prototype/results/demo/demo.json). Stage 3 shows both tests against the disabled limiter. Stages 4–6 show the old permit being revoked and what happens when the corrected test passes. The [audit log](justification-contract-prototype/results/demo/audit.json) contains the underlying records. To run the demo again, choose a fresh output directory.

## What the experiments showed

Across 1,100 controlled attempts, the controller that checked evidence only when issuing a permit allowed 80 effects without sufficient support. All four modes that checked again at execution recorded zero such effects. Those checks also blocked some otherwise admissible work. The dependency graph saved work when evidence stayed stable, but a simpler cache had lower median authorisation latency in that run. [Controller comparison](justification-contract-prototype/results/benchmark/REPORT.md) · [Load measurements](justification-contract-prototype/results/sweep/summary.csv) · [Findings](justification-contract-prototype/results/FINDINGS.md)

In a separate live-agent pilot, all three modes completed their tasks across 36 episodes, including the baseline. The resource recorded 66 deployment effects. No controller denied a request, so the pilot leaves open whether the extra check would have prevented an unsafe deployment. [Episode analysis](justification-contract-prototype/results/live-pilot/analysis/REPORT.md) · [All 36 episodes](justification-contract-prototype/results/live-pilot/episodes/)

To verify the saved pilot records offline and run the tests, use the same directory as the demo. The HTTP tests use local loopback connections.

```sh
python3 tools/verify_live_pilot.py
python3 -m unittest discover -s tests -v
```

The [prototype guide](justification-contract-prototype/README.md) includes the experiment commands. The [validation record](justification-contract-prototype/results/VALIDATION.md) and [HTTP protocol report](justification-contract-prototype/results/network/REPORT.md) document the implementation checks.

[MIT licence](LICENSE)
