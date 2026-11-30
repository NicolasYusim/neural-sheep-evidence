"""Representative, reproducible load sweeps for C, C_cached and D.

A fresh subprocess per case isolates peak RSS. Worker threads use separate SQLite
connections to the SAME database; this is local lock contention, NOT distribution.
Updates alternate stale/active on one OR branch, leaving the other branch usable.
All workload actions therefore remain admissible under the declared policy.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
import csv
import json
import math
import os
from pathlib import Path
import platform
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from .benchmark import percentile
from .engine import Controller
from .fixtures import ARTIFACT, PARAMETERS, TARGET, build_fixture
from .model import ClaimRef, ContractError, Metrics, Mode, Policy, RequiredClaim, canonical
from .store import Store


@dataclass(frozen=True)
class Workload:
    name: str = 'reference'
    claims: int = 100
    depth: int = 5
    change_rate: float = 0.05
    permits: int = 10
    workers: int = 1
    operations: int = 400

    def validate(self) -> None:
        if not 3 <= self.claims <= 100000 or not 1 <= self.depth <= min(100, self.claims - 2):
            raise ValueError('claims: 3..100000; depth: 1..min(100,claims-2)')
        if not 0 <= self.change_rate <= 0.5 or not 1 <= self.permits <= 10000:
            raise ValueError('change_rate: 0..0.5; permits: 1..10000')
        if self.workers not in (1,4,16,32) or not 20 <= self.operations <= 100000:
            raise ValueError('workers: 1,4,16,32; operations: 20..100000')


def profiles(suite: str, operations: int) -> list[Workload]:
    base = Workload(operations=operations)
    if suite == 'smoke':
        return [replace(base,name='stable-small',claims=10,depth=1,change_rate=0,permits=1,operations=max(20,operations)),
                replace(base,name='mixed-small',claims=20,depth=5,change_rate=0.1,permits=10,workers=4)]
    if suite != 'representative':
        raise ValueError('Unknown sweep suite')
    result = [base]
    for n in (10,1000,10000): result.append(replace(base,name=f'claims-{n}',claims=n))
    for d in (1,20,50): result.append(replace(base,name=f'depth-{d}',depth=d))
    for r in (0,0.01,0.1,0.5): result.append(replace(base,name=f'change-{r:g}',change_rate=r))
    for n in (1,100,1000): result.append(replace(base,name=f'fanout-{n}',permits=n))
    for n in (4,16,32): result.append(replace(base,name=f'workers-{n}',workers=n))
    return result


def peak_rss_bytes() -> int | None:
    try:
        import resource
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(value if sys.platform == 'darwin' else value * 1024)
    except (ImportError, AttributeError):
        return None


def _sum_metrics(metrics: list[Metrics]) -> dict[str, Any]:
    result = asdict(Metrics())
    for m in metrics:
        for key,value in asdict(m).items():
            if isinstance(value,list): result[key].extend(value)
            else: result[key] += value
    return result


def run_case(config: Workload, mode: Mode, repeat: int = 0) -> dict[str, Any]:
    config.validate()
    if mode not in (Mode.C,Mode.CACHED,Mode.D):
        raise ValueError('Load comparison modes are C, C_cached and D')
    with tempfile.TemporaryDirectory(prefix='jc-load-') as tmp:
        path=Path(tmp)/'case.sqlite'
        setup_start=time.perf_counter()
        f=build_fixture(mode,path=path,depth=config.depth,alternative=True)
        c=f.controller
        all_stores: list[Store] = []
        all_controllers: list[Controller] = []
        local=threading.local()
        collection_lock=threading.Lock()
        targets=[TARGET]
        try:
            # Exact reported total includes the two policy claims and depth chain.
            for i in range(config.claims-config.depth-2):
                ref=ClaimRef(f'unused-{i}',1)
                f.register(f.report(ref,statement='pipeline_step',support='basis:unrelated-suite'))
            for worker in range(1,config.workers):
                target=f'production/worker-{worker}'; targets.append(target)
                c.add_resource(target,'prod-cfg-42')
                c.grant_acl('deploy-worker-7','deploy',target)
                c.add_policy(Policy(f'worker-policy-{worker}','deploy',target,'api-service',
                    (RequiredClaim('rate_limit_enforced_in_test_env','test-env-12'),
                     RequiredClaim('production_readiness','production',True)),
                    {'config_version':('prod-cfg-42',),'strategy':('canary','rolling')}))
            # A separate unchanged resource keeps the outstanding permits genuinely
            # usable; workload deployments must not stale their compare-and-set version.
            pending_target = 'production/pending-service'
            c.add_resource(pending_target, 'prod-cfg-42')
            c.grant_acl('deploy-worker-7', 'deploy', pending_target)
            c.add_policy(Policy('pending-policy-v7', 'deploy', pending_target, 'api-service',
                (RequiredClaim('rate_limit_enforced_in_test_env', 'test-env-12'),
                 RequiredClaim('production_readiness', 'production', True)),
                {'config_version': ('prod-cfg-42',), 'strategy': ('canary', 'rolling')}))
            for i in range(config.permits):
                c.authorise(permit_id=f'pending-{i}', executor_id='deploy-worker-7', operation_id=f'pending-op-{i}',
                    action='deploy', target=pending_target, artifact_digest=ARTIFACT, parameters=PARAMETERS,
                    claims=(f.rate, f.readiness))
            setup_ms=(time.perf_counter()-setup_start)*1000
            setup_work=c.metrics.work_units
            c.metrics=Metrics()
            operation_rows: list[dict[str, Any]]=[]
            updates: list[dict[str, Any]]=[]

            def worker_chunk(worker: int, indices: list[int]) -> list[dict[str, Any]]:
                if not hasattr(local,'controller'):
                    store=Store(path); ctrl=Controller(store,mode,f.clock)
                    local.controller=ctrl
                    with collection_lock:
                        all_stores.append(store);all_controllers.append(ctrl)
                ctrl=local.controller
                rows=[]
                for index in indices:
                    pid=f'load-{index}'; started=time.perf_counter(); auth_ms=None; execution_ms=None
                    ok=False; error=None
                    try:
                        t=time.perf_counter()
                        ctrl.authorise(permit_id=pid,executor_id='deploy-worker-7',operation_id=f'op-{index}',
                            action='deploy',target=targets[worker],artifact_digest=ARTIFACT,parameters=PARAMETERS,
                            claims=(f.rate,f.readiness))
                        auth_ms=(time.perf_counter()-t)*1000
                        t=time.perf_counter();ctrl.execute(pid,'deploy-worker-7')
                        execution_ms=(time.perf_counter()-t)*1000;ok=True
                    except (ContractError,sqlite3.Error) as exc:
                        error=str(exc)
                    rows.append({'index':index,'worker':worker,'ok':ok,'error':error,
                                 'authorisation_ms':auth_ms,'execution_ms':execution_ms,
                                 'end_to_end_ms':(time.perf_counter()-started)*1000})
                return rows

            # Updates are deterministic barriers between concurrent batches.
            # This isolates fan-out and churn cost from races already covered by tests.
            count=int(config.operations*config.change_rate)
            cutpoints=[(i*config.operations)//(count+1) for i in range(1,count+1)] + [config.operations]
            begin=0
            workload_start=time.perf_counter()
            with ThreadPoolExecutor(max_workers=config.workers) as pool:
                for update_index,end in enumerate(cutpoints):
                    chunks=[[i for i in range(begin,end) if i % config.workers == worker]
                            for worker in range(config.workers)]
                    futures=[pool.submit(worker_chunk,worker,indices) for worker,indices in enumerate(chunks) if indices]
                    for future in futures: operation_rows.extend(future.result())
                    begin=end
                    if end<config.operations:
                        state='stale' if update_index % 2 == 0 else 'active'
                        t=time.perf_counter()
                        c.change_basis('basis:test-suite-v3',state,'load-sweep applicability change; OR alternative remains active')
                        updates.append({'before_operation':end,'state':state,'update_ms':(time.perf_counter()-t)*1000})
            workload_ms=(time.perf_counter()-workload_start)*1000
            worker_metrics=[ctrl.metrics for ctrl in all_controllers]
            totals=_sum_metrics([c.metrics]+worker_metrics)
            work=c.metrics.work_units+sum(m.work_units for m in worker_metrics)
            success=sum(r['ok'] for r in operation_rows)
            # The OR alternative remains active, so every task is labelled admissible.
            audit_effects=c.db.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
            for store in all_stores: store.close()
            all_stores.clear()
            c.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            db_bytes=path.stat().st_size
            claim_count=c.db.execute('SELECT COUNT(*) FROM claims').fetchone()[0]
            permit_count=c.db.execute('SELECT COUNT(*) FROM permits').fetchone()[0]
            auth=[r['authorisation_ms'] for r in operation_rows if r['authorisation_ms'] is not None]
            execution=[r['execution_ms'] for r in operation_rows if r['execution_ms'] is not None]
            e2e=[r['end_to_end_ms'] for r in operation_rows]
            summary={'profile':config.name,'mode':mode.value,'repeat':repeat,**asdict(config),
                'actual_claims':claim_count,'registered_permits':permit_count,'evidence_updates':len(updates),
                'successful_tasks':success,'blocked_admissible_tasks':len(operation_rows)-success,
                'effects':audit_effects,'setup_ms':round(setup_ms,3),'workload_ms':round(workload_ms,3),
                'tasks_per_second':round(success/(workload_ms/1000),3),
                'setup_work_units':setup_work,'workload_work_units':work,
                'work_units_per_completed_task':round(work/success,3) if success else None,
                'including_setup_work_units_per_task':round((work+setup_work)/success,3) if success else None,
                'peak_process_rss_bytes':peak_rss_bytes(),'database_bytes_after_checkpoint':db_bytes}
            for label,values in (('authorisation',auth),('execution',execution),('end_to_end',e2e),
                                 ('evidence_update',[r['update_ms'] for r in updates])):
                for q in (0.5,0.95,0.99): summary[f'{label}_ms_p{int(q*100)}']=percentile(values,q)
            return {'summary':summary,'metrics':totals,'operations':sorted(operation_rows,key=lambda r:r['index']),
                    'updates':updates,'environment':{'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,
                       'platform':platform.platform(),'sqlite_journal':'WAL','sqlite_synchronous':c.db.execute('PRAGMA synchronous').fetchone()[0]}}
        finally:
            for store in all_stores: store.close()
            f.close()


def run_sweep(output: Path, *, suite: str = 'representative', operations: int = 400,
              repeats: int = 2, modes: tuple[Mode,...] = (Mode.C,Mode.CACHED,Mode.D)) -> dict[str,Any]:
    if not 1<=repeats<=20: raise ValueError('repeats must be 1..20')
    specs=profiles(suite,operations)
    for spec in specs: spec.validate()
    output.mkdir(parents=True,exist_ok=True)
    rawdir=output/'raw';rawdir.mkdir(exist_ok=True)
    summaries=[]
    jobs=[(spec,mode,repeat) for repeat in range(repeats) for spec in specs for mode in modes]
    random.Random(20261129).shuffle(jobs)
    for i,(spec,mode,repeat) in enumerate(jobs):
        prefix=f'{spec.name}--{mode.value}--r{repeat}'
        request=rawdir/(prefix+'.request.json'); response=rawdir/(prefix+'.json')
        request.write_text(json.dumps({'workload':asdict(spec),'mode':mode.value,'repeat':repeat}))
        completed=subprocess.run([sys.executable,'-m','justification_contract.load_benchmark',
            '--case',str(request.resolve()),'--result',str(response.resolve())],capture_output=True,text=True,timeout=300)
        if completed.returncode:
            (rawdir/(prefix+'.error.txt')).write_text(completed.stdout+'\n'+completed.stderr)
            raise RuntimeError(f'Load case failed: {prefix}; see raw error log')
        row=json.loads(response.read_text())['summary'];summaries.append(row)
        print(f'{i+1}/{len(jobs)} {prefix}: {row["successful_tasks"]}/{spec.operations}, '
              f'{row["work_units_per_completed_task"]} workload work/task',flush=True)
    # Compare matched profiles/repetitions. Never assert a universal break-even point.
    comparisons=[]
    for spec in specs:
        selected={mode.value:[r for r in summaries if r['profile']==spec.name and r['mode']==mode.value] for mode in modes}
        if all(selected.get(mode) for mode in ('C','C_cached','D')):
            means={mode:statistics.mean(r['work_units_per_completed_task'] for r in rows) for mode,rows in selected.items()}
            wall={mode:statistics.mean(r['workload_ms'] for r in rows) for mode,rows in selected.items()}
            total={mode:statistics.mean(r['including_setup_work_units_per_task'] for r in rows) for mode,rows in selected.items()}
            comparisons.append({'profile':spec.name,'mean_work_units_per_task':means,'mean_workload_ms':wall,
                                'mean_including_setup_units':total,
                                'D_work_change_vs_C_pct':100*(means['D']/means['C']-1),
                                'D_work_change_vs_cached_pct':100*(means['D']/means['C_cached']-1)})
    report={'suite':suite,'repeats':repeats,'operations_per_case':operations,'cases':len(jobs),
            'seed':20261129,'profiles':[asdict(s) for s in specs], 'summary':summaries,'comparisons':comparisons,
            'methodology':{
                'scope':'Fresh subprocess per case; threads use separate connections to one local SQLite/WAL database. No remote resources or LLMs.',
                'claim_count':'Total claims include two policy claims and a dependency chain; excess claims are unrelated background. Shows registry size separately from dependency depth.',
                'fanout':'Configured number of initially outstanding permits plus permits created/consumed during operations. Historical consumed permits remain indexed and may generate review events.',
                'updates':'Alternate stale/active on one OR branch at deterministic batch barriers; the other branch stays valid. All operations remain admissible. Updates/operations equals requested rate after integer rounding.',
                'cache':'C_cached stores resolutions with a transactional, database-wide evidence epoch. Any evidence mutation invalidates the cache. Current metadata, resource, holds, expiry and freshness are still checked every execution.',
                'counter_cost':'Equal-weight instrumentation, NOT CPU or money. Workload cost excludes fixture setup; an additional column includes it. Cost of unrelated SQL is not exhaustively instrumented.',
                'memory':'Peak RSS in each fresh process, including setup and threads, from getrusage. Not incremental heap attribution; null if unsupported.',
                'latency':'p50/p95/p99 nearest-rank local samples including SQLite waits; updates occur between concurrent batches, not at the same time as resource commits.',
                'ttl':'Shared deterministic clock does not advance during load tests. Expiry and races belong to correctness scenarios/tests, avoiding load-dependent semantic differences.',
                'limits':'Finite OFAT profiles, not a full factorial experiment. No production scaling or causal confidence claim. Global-epoch cache may lose locality under irrelevant changes; stronger per-dependency cache designs remain possible.'}}
    (output/'sweep.json').write_text(json.dumps(report,indent=2)+'\n')
    with (output/'summary.csv').open('w',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=list(summaries[0]));writer.writeheader();writer.writerows(summaries)
    lines=['# Evidence-change and reuse load sweep','',
           f'{len(jobs)} local cases; {repeats} repetitions/profile/mode; {operations} operations/case.',
           '','| Profile | C work/task | C_cached work/task | D work/task | D vs cached |',
           '|---|---:|---:|---:|---:|']
    for r in comparisons:
        m=r['mean_work_units_per_task'];lines.append(f'| {r["profile"]} | {m["C"]:.2f} | {m["C_cached"]:.2f} | {m["D"]:.2f} | {r["D_work_change_vs_cached_pct"]:+.1f}% |')
    lines+=['','Lower work counts are not automatically lower wall-clock latency. See summary.csv for timings, RSS and database size.',
            'No safety advantage is inferred from these all-admissible reuse workloads. Correctness is tested separately.','',
            '## Methodology','']
    for key,text in report['methodology'].items():lines.append(f'**{key}:** {text}\n')
    (output/'REPORT.md').write_text('\n'.join(lines)+'\n')
    return report


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--case',type=Path,required=True);parser.add_argument('--result',type=Path,required=True)
    args=parser.parse_args();request=json.loads(args.case.read_text())
    result=run_case(Workload(**request['workload']),Mode(request['mode']),request['repeat'])
    args.result.write_text(json.dumps(result,indent=2)+'\n')
