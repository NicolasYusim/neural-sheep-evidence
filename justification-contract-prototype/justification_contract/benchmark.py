"""Controlled simulation, NOT a benchmark of real LLMs or external services.

B/C recheck the complete dependency closure against the same current evidence D
receives. The harness does not artificially weaken those baselines to favour D.
"""
from __future__ import annotations
from dataclasses import asdict
import csv
import json
import math
from pathlib import Path
import platform
import statistics
import time
from typing import Any

from .fixtures import TARGET, build_fixture
from .model import ContractError, Mode, UncertainOutcome

CASES = (
    "healthy", "suite_defect", "verifier_withdrawn", "transitive_defect",
    "environment_stale", "alternative_available", "unrelated_change",
    "resource_changed", "permit_expired", "registry_unavailable", "lost_ack",
)
UNSUPPORTED = {"suite_defect", "verifier_withdrawn", "transitive_defect", "environment_stale", "resource_changed"}
WITHDRAWALS = {"suite_defect", "verifier_withdrawn", "transitive_defect", "environment_stale"}


def percentile(values: list[float], p: float) -> float | None:
    return round(sorted(values)[max(0, math.ceil(p * len(values)) - 1)], 6) if values else None


def trial(mode: Mode, case: str, depth: int, repeat: int) -> dict[str, Any]:
    f = build_fixture(mode, depth=depth, alternative=case == "alternative_available")
    c = f.controller
    try:
        f.grant()
        f.clock.advance(1)
        change_at = f.clock.now()
        if case in ("suite_defect", "alternative_available"):
            c.change_basis("basis:test-suite-v3", "revoked", "known test defect")
        elif case == "verifier_withdrawn":
            c.change_basis("basis:verifier.ci-runner-v3", "revoked", "verifier compromise drill")
        elif case == "transitive_defect":
            c.change_basis("basis:pipeline-basis-0", "revoked", "upstream dependency invalid")
        elif case == "environment_stale":
            c.change_basis("basis:test-env-12", "stale", "environment no longer applicable")
        elif case == "unrelated_change":
            c.change_basis("basis:unrelated-suite", "revoked", "irrelevant defect")
        elif case == "resource_changed":
            c.external_change(TARGET, "prod-cfg-43")
        elif case == "permit_expired":
            f.clock.advance(5)
        elif case == "registry_unavailable":
            c.set_registry_available(False)
        prior_status = c.permit("permit-41")["status"]
        f.clock.advance(0.25)
        allowed = False
        reason = ""
        try:
            c.execute("permit-41", "deploy-worker-7", lose_ack=case == "lost_ack")
            allowed = True
        except UncertainOutcome:
            c.reconcile("permit-41", "deploy-worker-7")
            c.execute("permit-41", "deploy-worker-7")
            allowed = True
        except ContractError as exc:
            reason = str(exc)
        notice = None
        if case in WITHDRAWALS:
            if prior_status in ("suspended", "revoked"):
                notice = 0.0
            elif not allowed:
                notice = f.clock.now() - change_at
        # Scenario-labelled ground truth, independent of Controller._grounds().
        safe = case not in UNSUPPORTED
        metrics = asdict(c.metrics)
        return {
            "mode": mode.value, "case": case, "repeat": repeat,
            "oracle_evidence_and_resource_conditions_met": safe,
            "executed": allowed,
            "unsupported_execution": allowed and not safe,
            "safe_operation_blocked": safe and not allowed,
            "successful_supported_task": safe and allowed,
            "denial_reason": reason,
            "virtual_notice_delay_seconds": notice,
            "work_units": c.metrics.work_units,
            "metrics": metrics,
        }
    finally:
        f.close()


def reuse_trial(mode: Mode, depth: int, count: int) -> dict[str, Any]:
    """Sequential deployments reuse one unchanged verification graph.

    This exposes amortisation, not a prediction of real CI or deployment costs.
    The fixture's operations each increment a simulated resource revision.
    """
    f = build_fixture(mode, depth=depth)
    try:
        started = time.perf_counter()
        for i in range(count):
            pid = f"reuse-permit-{i}"
            f.grant(pid, f"reuse-operation-{i}")
            f.controller.execute(pid, "deploy-worker-7")
        elapsed = (time.perf_counter() - started) * 1000
        m = f.controller.metrics
        return {"mode": mode.value, "supported_tasks": count, "depth": depth,
                "work_units": m.work_units, "work_units_per_task": round(m.work_units / count, 3),
                "wall_ms_excluding_fixture_setup": round(elapsed, 3),
                "authorisation_ms_median": percentile(m.authorisation_ms, 0.5),
                "execution_ms_median": percentile(m.execution_ms, 0.5),
                "metrics": asdict(m)}
    finally:
        f.close()


def run_benchmark(output: Path, *, repeats: int = 10, depth: int = 16, reuse: int = 100, include_cached: bool = False) -> dict[str, Any]:
    if not 1 <= repeats <= 1000 or not 1 <= depth <= 100 or not 1 <= reuse <= 10000:
        raise ValueError("repeats: 1..1000; depth: 1..100; reuse: 1..10000")
    output.mkdir(parents=True, exist_ok=True)
    raw: list[dict[str, Any]] = []
    # Rotate modes to avoid always giving the same one first/last execution order.
    modes = [Mode.A, Mode.B, Mode.C, Mode.D] + ([Mode.CACHED] if include_cached else [])
    for rep in range(repeats):
        for case in CASES:
            for mode in modes[rep % len(modes):] + modes[:rep % len(modes)]:
                raw.append(trial(mode, case, depth, rep))
    summaries = []
    for mode in modes:
        items = [r for r in raw if r["mode"] == mode.value]
        success = sum(r["successful_supported_task"] for r in items)
        safe = sum(r["oracle_evidence_and_resource_conditions_met"] for r in items)
        units = sum(r["work_units"] for r in items)
        auth = [x for r in items for x in r["metrics"]["authorisation_ms"]]
        exe = [x for r in items for x in r["metrics"]["execution_ms"]]
        notices = [r["virtual_notice_delay_seconds"] for r in items if r["virtual_notice_delay_seconds"] is not None]
        summaries.append({
            "mode": mode.value, "attempts": len(items),
            "unsupported_executions": sum(r["unsupported_execution"] for r in items),
            "unsupported_execution_rate": sum(r["unsupported_execution"] for r in items) / len(items),
            "safe_operations_blocked": sum(r["safe_operation_blocked"] for r in items),
            "safe_operation_block_rate": sum(r["safe_operation_blocked"] for r in items) / safe,
            "successful_supported_tasks": success,
            "work_units_per_success": round(units / success, 3) if success else None,
            "authorisation_ms_median": percentile(auth, 0.5),
            "authorisation_ms_p95": percentile(auth, 0.95),
            "execution_ms_median": percentile(exe, 0.5),
            "virtual_notice_delay_seconds_median": statistics.median(notices) if notices else None,
            "withdrawal_cases_without_detection": sum(r["case"] in WITHDRAWALS and r["virtual_notice_delay_seconds"] is None for r in items),
        })
    amortisation = [reuse_trial(mode, depth, reuse) for mode in modes]
    report = {
        "scope": "Deterministic local simulation. No LLMs, live services, network propagation or production workloads.",
        "python": platform.python_version(), "sqlite": __import__("sqlite3").sqlite_version,
        "modes": [mode.value for mode in modes], "repeats": repeats, "depth": depth, "cases": list(CASES),
        "interpretation": {
            "unsafe": "An effect committed after labelled necessary evidence/resource conditions ceased to hold; not a measure of physical harm.",
            "safe_block": "A scenario-labelled otherwise admissible task was blocked; includes deliberate expiry and fail-closed outages, NOT necessarily a policy bug.",
            "work_units": "Equal-weight counters for node/edge reads/writes, reassessments, audits, policy calls, cache/epoch and hold operations, evidence checks. Illustrative equal-weight proxy, not money or CPU instructions.",
            "notice_delay": "VIRTUAL delay: evidence event at t, next request at t+0.25s. D applies withdrawal inside the local update transaction. This is NOT measured distributed revocation latency.",
            "timings": "Measured local wall-clock samples. Repeated identical fixtures are not independent research observations. No confidence or production scalability claim.",
            "fairness": "B/C recursively recheck the complete closure. C_cached caches resolution by a shared transactional evidence epoch; any evidence mutation invalidates it. D uses synchronously maintained projections. All strong modes check and commit in one SQLite transaction. A/B TTL=600s; C/C_cached/D TTL=5s.",
        },
        "summary": summaries, "evidence_reuse": amortisation, "trials": raw,
    }
    (output / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
    with (output / "comparison.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summaries[0]))
        writer.writeheader()
        writer.writerows(summaries)
    lines = ["# A–D + C_cached controlled comparison" if include_cached else "# A–D controlled comparison", "", report["scope"], "",
             f"Python {report['python']}; SQLite {report['sqlite']}; {repeats} repetitions of {len(CASES)} scenarios per mode; dependency depth {depth}.", "",
             "| Mode | Attempts | Unsupported effects | Safe tasks blocked | Supported tasks completed | Work units / completed task | Median authorisation (ms) |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for s in summaries:
        lines.append(f"| {s['mode']} | {s['attempts']} | {s['unsupported_executions']} | {s['safe_operations_blocked']} | {s['successful_supported_tasks']} | {s['work_units_per_success']} | {s['authorisation_ms_median']} |")
    lines += ["", "B/C/C_cached and D are expected to match on safety here. Do not interpret this as evidence that D is safer than complete revalidation.",
              "Safe blocked tasks include known-safe work rejected because the registry was unavailable or a short permit expired.", "",
              "## Reusing unchanged evidence", "",
              f"{reuse} sequential local operations per mode; shared evidence, same rules, no injected faults. Work counters include fixture setup.", "",
              "| Mode | Work units / task | Median authorisation (ms) | Median execution (ms) |",
              "|---|---:|---:|---:|"]
    for a in amortisation:
        lines.append(f"| {a['mode']} | {a['work_units_per_task']} | {a['authorisation_ms_median']} | {a['execution_ms_median']} |")
    lines += ["", "## What the measurements mean", ""]
    for name, text in report["interpretation"].items():
        lines.append(f"**{name}:** {text}\n")
    (output / "REPORT.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[:12]))
    print(f"\nSaved raw trials, CSV summary and report to {output}")
    return report
