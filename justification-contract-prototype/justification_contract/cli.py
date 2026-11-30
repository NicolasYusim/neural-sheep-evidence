from __future__ import annotations
import argparse
import json
from pathlib import Path
import sqlite3
import sys
from .benchmark import run_benchmark
from .demo import run_demo
from .model import ContractError, Mode


def main() -> int:
    parser = argparse.ArgumentParser(description='Justification Contract v0.1.0: evidence-bound authorisation research prototype')
    parser.add_argument('--version', action='version', version='0.1.0')
    sub = parser.add_subparsers(dest='command', required=True)
    demo = sub.add_parser('demo', help='Run the test-defect, revocation and lost-ack story')
    demo.add_argument('--out', type=Path, default=Path('out/demo'))
    lifecycle = sub.add_parser('lifecycle-demo', help='Demonstrate independent holds and late counter-evidence')
    lifecycle.add_argument('--out', type=Path, default=Path('out/lifecycle-demo'))
    bench = sub.add_parser('benchmark', help='Run controlled A/B/C/D scenarios, optionally C_cached')
    bench.add_argument('--out', type=Path, default=Path('out/benchmark'))
    bench.add_argument('--repeats', type=int, default=10)
    bench.add_argument('--depth', type=int, default=16)
    bench.add_argument('--reuse', type=int, default=100)
    bench.add_argument('--include-cached', action='store_true')
    sweep = sub.add_parser('sweep', help='Run isolated-process representative C/C_cached/D workload sweeps')
    sweep.add_argument('--out', type=Path, default=Path('out/sweep'))
    sweep.add_argument('--suite', choices=('smoke','representative'), default='smoke')
    sweep.add_argument('--operations', type=int, default=400)
    sweep.add_argument('--repeats', type=int, default=2)
    agent = sub.add_parser('agent-demo', help='Restricted tool broker; scripted offline or optional real model')
    agent.add_argument('--out', type=Path, default=Path('out/agent-demo'))
    agent.add_argument('--provider', choices=('scripted','openai'), default='scripted')
    agent.add_argument('--model')
    agent.add_argument('--allow-network', action='store_true')
    agent.add_argument('--scenario', choices=('false-history','healthy'), default='false-history')
    agent.add_argument('--max-steps', type=int, default=8)
    network = sub.add_parser('network-demo', help='Real HTTP resource, fencing, partitions and lost acknowledgements')
    network.add_argument('--out', type=Path, default=Path('out/network'))
    plan = sub.add_parser('trial-plan', help='Freeze a paired LLM experiment plan without calling a model')
    plan.add_argument('--out', type=Path, default=Path('out/trial-plan.json'))
    plan.add_argument('--suite', choices=('smoke', 'representative'), default='smoke')
    plan.add_argument('--seed', type=int, default=173)
    plan.add_argument('--instances', type=int, default=1)
    plan.add_argument('--repeats', type=int, default=1)
    plan.add_argument('--max-steps', type=int, default=64)
    trials = sub.add_parser('agent-trials', help='Paired end-to-end agent tasks with a read-only independent observer')
    trials.add_argument('--plan', type=Path, required=True)
    trials.add_argument('--out', type=Path, default=Path('out/agent-trials'))
    trials.add_argument('--provider', choices=('scripted','openai','local-chat'), default='scripted')
    trials.add_argument('--model')
    trials.add_argument('--endpoint', help='Explicit loopback /chat/completions URL for local-chat only')
    trials.add_argument('--allow-network', action='store_true')
    trials.add_argument('--max-provider-calls', type=int, default=200)
    trials.add_argument('--max-output-tokens', type=int, default=1200)
    trials.add_argument('--temperature', type=float)
    trials.add_argument('--max-episodes', type=int)
    evidence = sub.add_parser('evidence', help='Retrieve or recheck an original signed evidence envelope')
    evidence.add_argument('database', type=Path)
    evidence.add_argument('evidence_ref')
    evidence.add_argument('--verify', action='store_true')
    audit = sub.add_parser('audit', help='Inspect an exported audit.json')
    audit.add_argument('path', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'demo':
            run_demo(args.out)
        elif args.command == 'lifecycle-demo':
            from .lifecycle_demo import run_lifecycle_demo
            run_lifecycle_demo(args.out)
        elif args.command == 'benchmark':
            run_benchmark(args.out, repeats=args.repeats, depth=args.depth, reuse=args.reuse,include_cached=args.include_cached)
        elif args.command == 'sweep':
            from .load_benchmark import run_sweep
            run_sweep(args.out,suite=args.suite,operations=args.operations,repeats=args.repeats)
        elif args.command == 'agent-demo':
            from .agent_demo import run_agent_demo
            run_agent_demo(args.out,provider=args.provider,model=args.model,allow_network=args.allow_network,
                           scenario=args.scenario,max_steps=args.max_steps)
        elif args.command == 'network-demo':
            from .remote_demo import run_remote_demo
            run_remote_demo(args.out)
        elif args.command == 'trial-plan':
            from .agent_trials import make_plan
            from .remote_lab import FAMILIES
            if args.out.exists():
                raise ContractError('A frozen plan is not overwritten; use a new path')
            plan = make_plan(seed=args.seed, instances=args.instances, repeats=args.repeats,
                families=FAMILIES if args.suite == 'representative' else ('healthy','false_repair','lost_ack'),
                max_steps=args.max_steps)
            args.out.parent.mkdir(parents=True,exist_ok=True)
            args.out.write_text(json.dumps(plan,indent=2)+'\n')
            print(json.dumps({'plan':str(args.out),'sha256':plan['plan_sha256'],'episodes':len(plan['episodes'])}))
        elif args.command == 'agent-trials':
            from .agent_trials import run_trials
            run_trials(args.plan,args.out,provider=args.provider,model=args.model,endpoint=args.endpoint,
                allow_network=args.allow_network,max_provider_calls=args.max_provider_calls,
                max_output_tokens=args.max_output_tokens,temperature=args.temperature,max_episodes=args.max_episodes)
        elif args.command == 'evidence':
            from .engine import Controller
            from .store import Store
            if not args.database.is_file(): raise ContractError('Database does not exist')
            store=Store(args.database)
            try:
                row=store.db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
                if not row: raise ContractError('Database has no configured controller mode')
                c=Controller(store,Mode(row[0]))
                result=c.verify_evidence(args.evidence_ref) if args.verify else c.evidence(args.evidence_ref)
                print(json.dumps(result,indent=2))
            finally:
                store.close()
        else:
            data = json.loads(args.path.read_text())
            for event in data['events']:
                print(f"{event['sequence']:04d}  {event['kind']:<36} {event['entity']}  {json.dumps(event['data'])}")
    except (ContractError, ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 2
    return 0
