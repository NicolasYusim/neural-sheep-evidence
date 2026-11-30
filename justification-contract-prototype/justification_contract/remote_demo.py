"""Executed network fault scenarios. Repetitions are NOT independent agent tasks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import platform
import sqlite3
import time
from typing import Any

from .model import ContractError
from .remote import RemoteRejected, TransportUnknown
from .remote_lab import RemoteLab


def caught(call: Any) -> dict[str, Any]:
    try: return {'returned': call()}
    except (ContractError, RuntimeError) as exc:
        return {'exception':type(exc).__name__,'code':getattr(exc,'code',None),'message':str(exc)}


def wait_for_barrier(lab: RemoteLab) -> None:
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        if lab.resource.observer.post('/observe',{})['execution_waiting']: return
        time.sleep(0.01)
    raise AssertionError('Resource did not reach the test barrier')


def run_remote_scenario(root: Path, name: str) -> dict[str, Any]:
    with RemoteLab(root,proxy=True,lease_seconds=0.2 if name=='partition_expiry' else 2.0) as lab:
        trace: list[dict[str,Any]]=[]
        grant=lab.permit(); ticket=lab.authority.ticket(grant['id'],'deploy-worker-7')
        event={'kind':'basis','key':'basis:test-suite-v4','validity':'revoked','reason':'Independently registered test defect'}
        if name=='normal':
            trace.append({'execute':lab.authority.execute(ticket)})
            expected_effects=1
        elif name=='acknowledged_revocation':
            trace.append({'revocation':lab.authority.mutate(event)})
            trace.append(caught(lambda:lab.authority.execute(ticket)))
            assert trace[-1].get('code')=='fenced'
            expected_effects=0
        elif name=='lost_fence_ack':
            lab.proxy.configure(lost_reply_prefixes=['/control/fence'])
            trace.append(caught(lambda:lab.authority.mutate(event)))
            assert lab.authority.channel()['phase']=='pending'
            trace.append(caught(lambda:lab.authority.execute(ticket)))
            assert trace[-1].get('code')=='fenced'
            lab.proxy.configure()
            trace.append({'outbox_retry':lab.authority.flush()})
            expected_effects=0
        elif name=='pending_window':
            lab.proxy.configure(blocked_prefixes=['/control/'])
            trace.append(caught(lambda:lab.authority.mutate(event)))
            assert lab.authority.channel()['phase']=='pending'
            trace.append(caught(lambda:lab.authority.ticket(grant['id'],'deploy-worker-7')))
            trace.append({'already_issued_ticket':lab.authority.execute(ticket)})
            expected_effects=1
            trace.append({'interpretation':'An unacknowledged revocation cannot instantly stop a previously issued ticket. '
                          'This is an explicitly demonstrated residual window, NOT a safety guarantee.'})
            lab.proxy.configure()
            trace.append({'acknowledged_later':lab.authority.flush()})
        elif name=='partition_expiry':
            lab.proxy.configure(blocked_prefixes=['/control/'])
            trace.append(caught(lambda:lab.authority.mutate(event)))
            time.sleep(0.25)
            trace.append(caught(lambda:lab.authority.execute(ticket)))
            assert trace[-1].get('code') in ('expired','authority_lease_expired')
            expected_effects=0
        elif name=='fence_races_request':
            lab.resource.admin.post('/control/fault',{'name':'pause_before_transaction','enabled':True})
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending=pool.submit(caught,lambda:lab.authority.execute(ticket))
                wait_for_barrier(lab)
                trace.append({'revocation':lab.authority.mutate(event)})
                lab.resource.admin.post('/control/fault',{'name':'pause_before_transaction','enabled':False})
                trace.append(pending.result(timeout=5))
            assert trace[-1].get('code')=='fenced'
            expected_effects=0
        elif name=='lost_execution_ack':
            lab.resource.admin.post('/control/fault',{'name':'drop_next_ack','enabled':True})
            trace.append(caught(lambda:lab.authority.execute(ticket)))
            assert trace[-1].get('exception')=='TransportUnknown'
            trace.append({'reconcile':lab.authority.reconcile(ticket)})
            trace.append({'retry':lab.authority.execute(ticket)})
            assert trace[-1]['retry']['replayed']
            expected_effects=1
        elif name=='resource_precondition':
            lab.resource.admin.post('/control/change',{'config_version':'prod-cfg-43'})
            trace.append(caught(lambda:lab.authority.execute(ticket)))
            assert trace[-1].get('code')=='resource_changed'
            expected_effects=0
        elif name=='transaction_rollback':
            lab.resource.admin.post('/control/fault',{'name':'fail_before_commit','enabled':True})
            trace.append(caught(lambda:lab.authority.execute(ticket)))
            assert lab.resource.observer.post('/observe',{})['state']['effect_count']==0
            trace.append({'reconcile':lab.authority.reconcile(ticket)})
            assert trace[-1]['reconcile']['execution_status']=='unknown'
            trace.append({'retry':lab.authority.execute(ticket)})
            expected_effects=1
        else: raise ValueError(name)
        observed=lab.resource.observer.post('/observe',{})
        assert observed['state']['effect_count']==expected_effects
        result={'scenario':name,'passed':True,'expected_effects':expected_effects,'trace':trace,
                'independent_resource_observation':observed,'authority_events':lab.f.controller.events(),
                'channel':lab.authority.channel(),'live_llm_used':False}
    (root/'scenario.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


NETWORK_SCENARIOS=('normal','acknowledged_revocation','lost_fence_ack','pending_window','partition_expiry',
                   'fence_races_request','lost_execution_ack','resource_precondition','transaction_rollback')


def run_remote_demo(out: Path) -> dict[str,Any]:
    out.mkdir(parents=True,exist_ok=True)
    results=[run_remote_scenario(out/name,name) for name in NETWORK_SCENARIOS]
    report={'version':'0.1.0','python':platform.python_version(),'sqlite':sqlite3.sqlite_version,
            'transport':'real loopback HTTP; resource and fault proxy are separate processes',
            'state':'separate controller.sqlite and resource.sqlite; no cross-database transaction',
            'scenarios':results,'passed':sum(r['passed'] for r in results),'independent_agent_tasks':0,
            'scope':'Protocol litmus tests, not a production distributed-system benchmark or LLM evaluation.'}
    (out/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    lines=['# Resource-bound execution: network litmus tests','',
        'Real loopback HTTP, separate processes and separate database files. No cross-database atomicity is assumed.', '',
        '| Scenario | Check passed | Committed effects |','|---|---|---:|']
    lines += [f"| {r['scenario']} | {r['passed']} | {r['independent_resource_observation']['state']['effect_count']} |" for r in results]
    lines += ['', 'The `pending_window` case intentionally allows one previously issued ticket before the resource acknowledges revocation. '
              'A pending authority record is not an effective resource-side revocation. '
              'New tickets and lease renewals stop while pending. An acknowledged fence prevents older-generation effects; '
              'a partition eventually stops old tickets when their bounded lease/deadline expires.', '',
              'These nine deterministic protocol cases are nine test constructions, not nine independently sampled agent tasks. '
              'The barriers deliberately control arrival order. They do not estimate real-network failure rates or tail latency.', '',
              'HTTP is unencrypted loopback with fresh bearer/HMAC credentials. A production service needs authenticated transport, '
              'resource-specific enforcement and operational clock/recovery assumptions. No arbitrary third-party API gains these guarantees automatically.']
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps({'network_scenarios_passed':report['passed'],'total':len(results),'live_llm_used':False,'out':str(out)}))
    return report
