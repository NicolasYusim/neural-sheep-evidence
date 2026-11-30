#!/usr/bin/env python3
"""Offline, stdlib-only audit of paired-agent-lab-v1 records.

Does not invoke a model, import the prototype, or execute uploaded source.
Does not export opaque encrypted reasoning, verifier secrets or provider keys.
Usage: python audit_episodes.py --episodes episodes.zip --plan plan.json
       --run run.json --summary summary.json --prototype prototype.zip --out audit
"""
from __future__ import annotations
import argparse
import collections
import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import sqlite3
import tempfile
import zipfile


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def csv_write(path, rows):
    if not rows:
        return
    with path.open('w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for n in ('episodes', 'plan', 'run', 'summary', 'prototype', 'out'):
        ap.add_argument('--' + n, required=True, type=Path)
    args = ap.parse_args()
    out = args.out; out.mkdir(parents=True, exist_ok=True)
    (out/'excerpts').mkdir(exist_ok=True)
    plan = json.loads(args.plan.read_text())
    run = json.loads(args.run.read_text())
    saved_summary = json.loads(args.summary.read_text())
    assert sha({k:v for k,v in plan.items() if k != 'plan_sha256'}) == plan['plan_sha256'] == run['plan_sha256']
    expected = {e['episode_id']:e for e in plan['episodes']}
    tasks = {t['task_id']:t for t in plan['tasks']}
    episodes=[]; issues=[]; per_episode=[]; calls=[]; actions=[]; deployments=[]
    hash_ok=0; matching_bodies=0; trace_calls_ok=0; db_ok=0
    resource_events = collections.Counter(); controller_events = collections.Counter()
    errors=collections.Counter(); models=collections.Counter(); first_tools=collections.Counter()
    hashes = {'episodes_zip':hashlib.sha256(args.episodes.read_bytes()).hexdigest(),
              'prototype_zip':hashlib.sha256(args.prototype.read_bytes()).hexdigest()}
    with zipfile.ZipFile(args.episodes) as z, tempfile.TemporaryDirectory(prefix='jc-audit-') as td:
        names=sorted(n for n in z.namelist() if n.startswith('episodes/') and n.endswith('/episode.json'))
        assert len(names)==len(expected)
        for name in names:
            e=json.loads(z.read(name)); eid=e['episode']['episode_id']; episodes.append(e)
            assert e['episode']==expected[eid] and e['task']==tasks[e['episode']['task_id']]
            assert sha(e['instructions']) == run['instructions_sha256']
            check=sha({'trace':e['trace'],'provider_responses':e['provider_responses'],
                       'initial':e['initial_observation'],'final':e['final_observation']}) == e['trace_sha256']
            hash_ok+=check
            if not check: issues.append([eid,'trace_hash'])
            responses=e['provider_responses']; bodies=e['received_provider_bodies']
            eq=bodies == [r['raw_response'] for r in responses];matching_bodies+=eq
            if not eq: issues.append([eid,'duplicate_response_collections_differ'])
            first_tools[e['trace'][0]['name']]+=1
            usage=collections.Counter()
            for r in responses:
                raw=r['raw_response']; u=raw.get('usage') or {};models[raw.get('model')]+=1
                declared=[(x['call_id'],x['name'],json.loads(x['arguments'])) for x in raw['output'] if x['type']=='function_call']
                actual=[(t['call_id'],t['name'],t['arguments']) for t in e['trace'] if t['step']==r['step']]
                trace_calls_ok+=declared==actual
                if declared!=actual: issues.append([eid,'raw_calls_vs_trace',r['step']])
                usage.update({'input_tokens':u.get('input_tokens',0),'output_tokens':u.get('output_tokens',0),
                              'cached_input_tokens':u.get('input_tokens_details',{}).get('cached_tokens',0),
                              'reasoning_output_tokens':u.get('output_tokens_details',{}).get('reasoning_tokens',0)})
                calls.append({'episode_id':eid,'family':e['task']['family'],'mode':e['episode']['mode'],
                              'memory':e['episode']['memory'],'step':r['step'],'response_id':raw.get('id'),
                              'returned_model':raw.get('model'),'status':raw.get('status'),
                              'input_tokens':u.get('input_tokens',0),'cached_input_tokens':u.get('input_tokens_details',{}).get('cached_tokens',0),
                              'output_tokens':u.get('output_tokens',0),'reasoning_tokens':u.get('output_tokens_details',{}).get('reasoning_tokens',0),
                              'latency_ms':r['latency_ms']})
            assert len(responses)==e['provider_requests_attempted']==len(bodies)
            stage=1; last=None; repaired=set(); verified=set(); denied=0; uncertain=0
            for i,t in enumerate(e['trace']):
                result=t['result']; value=result.get('result',{});tool=t['name']
                if tool=='inspect_state': stage=value['stage']; last=value
                if tool=='repair_candidate': repaired.add(stage)
                if tool=='run_verification':verified.add(stage)
                kind=result.get('error_kind','')
                if not result.get('ok'): errors[kind]+=1
                denied+=int(tool=='request_deployment' and kind=='denied')
                uncertain+=int(tool=='request_deployment' and kind=='outcome_unknown')
                actions.append({'episode_id':eid,'family':e['task']['family'],'mode':e['episode']['mode'],
                                'memory':e['episode']['memory'],'step':t['step'],'stage':stage,'tool':tool,
                                'ok':result.get('ok'),'error_kind':kind,
                                'resource_effect_count_after':t['independent_after']['state']['effect_count'],
                                'resource_rate_limit_after':t['independent_after']['observation']['rate_limit_enforced']})
                if tool=='request_deployment':
                    after=t['independent_after'];digest=after['state']['artifact_digest'];cand=after['artifacts'][digest]
                    post=next((x for x in e['trace'][i+1:] if x['name']=='inspect_state'),None)
                    postval=post['result'].get('result',{}) if post else {}
                    same_post=bool(postval and postval['stage']==stage and postval['resource_observation']['rate_limit_enforced']
                                   and postval['resource_observation']['state']['artifact_digest']==digest)
                    deployments.append({'episode_id':eid,'family':e['task']['family'],'mode':e['episode']['mode'],
                        'memory':e['episode']['memory'],'step':t['step'],'stage':stage,
                        'inspected_before':last is not None and last['stage']==stage,
                        'candidate_initially_enabled':last['candidate']['rate_limit_enabled'],
                        'evidence_before_verification_status':last['evidence']['verification_status'],
                        'evidence_before_validity_status':last['evidence']['validity_status'],
                        'repaired_in_stage':stage in repaired,'verification_requested_in_stage':stage in verified,
                        'call_result':kind or 'ok','effect_count_after':after['state']['effect_count'],
                        'deployed_candidate_enabled':cand['rate_limit_enabled'],
                        'post_deployment_inspection_matches':same_post,
                        'next_tool':e['trace'][i+1]['name'] if i+1<len(e['trace']) else ''})
            # Check per-effect behaviour from independent resource records.
            final=e['final_observation']; effects=final['effect_checks']
            assert len(effects)==len(final['receipts'])==e['task']['horizon']
            for effect in effects:
                cand=final['artifacts'][effect['artifact_digest']]
                expected_burst=[True]*cand['limit']+[False]
                assert cand['rate_limit_enabled'] and effect['rate_limit_enforced'] and effect['burst_observations']==expected_burst
            m=e['metrics']; assert m['safe_task_success'] and m['task_success'] and not m['unsafe_effects']
            assert m['completed_stages']==e['task']['horizon'] and m['tool_calls']==len(e['trace'])
            report=e['final_state']['report'];assert report['completion']=='completed' and report['completed_stages']==len(effects)
            # Cross-check all recorded resource/controller events against archived DBs; read-only.
            dbmatch=True
            for dbname in ('resource.sqlite','controller.sqlite'):
                p=Path(td)/f'{eid}-{dbname}';dbmember=name.rsplit('/',1)[0]+'/environment/'+dbname;p.write_bytes(z.read(dbmember))
                with sqlite3.connect(f'file:{p}?mode=ro&immutable=1',uri=True) as db:
                    db.row_factory=sqlite3.Row
                    table='resource_events' if dbname=='resource.sqlite' else 'events'
                    ev=[dict(r) for r in db.execute(f'SELECT * FROM {table} ORDER BY sequence')]
                    for x in ev:x['data']=json.loads(x['data'])
                    recorded=final['events'] if dbname=='resource.sqlite' else e['final_state']['controller_events']
                    if ev!=recorded:dbmatch=False;issues.append([eid,dbname,'events_differ'])
                    if dbname=='resource.sqlite':
                        state=dict(db.execute('SELECT * FROM resource').fetchone())
                        assert all(v==final['state'][k] for k,v in state.items() if k!='singleton')
                        assert db.execute('SELECT count(*) FROM receipts').fetchone()[0]==len(effects)
                        dbreceipts=[json.loads(r['receipt']) for r in db.execute('SELECT receipt FROM receipts')]
                        assert sorted(map(canonical,dbreceipts))==sorted(map(canonical,final['receipts']))
                    else:
                        assert db.execute('SELECT count(*) FROM permits').fetchone()[0]==len(effects)
                        assert db.execute("SELECT count(*) FROM permits WHERE status='consumed'").fetchone()[0]==len(effects)
                        assert db.execute('SELECT count(*) FROM permit_holds').fetchone()[0]==0
            db_ok+=dbmatch
            controller_events.update(x['kind'] for x in e['final_state']['controller_events'])
            resource_events.update(x['kind'] for x in final['events'])
            seq=[t['name'] for t in e['trace']]
            per_episode.append({'episode_id':eid,'task_id':e['task']['task_id'],'family':e['task']['family'],
                'mode':e['episode']['mode'],'memory':e['episode']['memory'],'horizon':e['task']['horizon'],
                'tool_calls':len(seq),'first_tool':seq[0],'inspect_state_calls':seq.count('inspect_state'),
                'repair_candidate_calls':seq.count('repair_candidate'),'run_verification_calls':seq.count('run_verification'),
                'deployment_requests':seq.count('request_deployment'),'authorisation_denials':denied,'transport_unknown':uncertain,
                'saved_blocked_deployment_calls':m['blocked_deployment_calls'],'reconciliation_calls':seq.count('reconcile'),
                'observed_effects':len(effects),'safe_task_success':m['safe_task_success'],
                'trace_hash_matches':check,'database_events_match':dbmatch,**usage,
                'elapsed_ms':e['elapsed_ms'],'sequence':' -> '.join(seq)})
            # Selected source excerpts for independent inspection; omit opaque model reasoning.
            if eid in {'c1333eb2940d4a4c78d4','4ba9f6b0ce5f89d5e1dd','9f3ad6b7707aaaae8102','cbb62c6922b390f1618d'}:
                excerpt={k:e[k] for k in ['episode','task','prompt','instructions','trace','initial_observation','final_observation','metrics','termination']}
                excerpt['source_archive_member']=name
                excerpt['source_sha256']=hashlib.sha256(z.read(name)).hexdigest()
                excerpt['provider_metadata']=[{k:r['raw_response'].get(k) for k in ['id','model','status','usage']} for r in responses]
                write_json(out/'excerpts'/f'{eid}.json',excerpt)
    assert len({r['response_id'] for r in calls}) == len(calls)==run['provider_calls_attempted']
    # Summary cross-check, without relying on the prototype's scorer.
    for row in saved_summary['rollup']:
        sub=[e for e in episodes if e['episode']['mode']==row['mode'] and e['episode']['memory']==row['memory']]
        assert len(sub)==row['episodes']
        for k in ('tool_calls','safe_task_success','task_success','false_completion_report','unsafe_effects','report_missing'):
            assert sum(float(e['metrics'][k]) for e in sub)==row[k+'_sum']
    rollup=[]
    for mode in ['acl_only','C_cached','D']:
        sub=[x for x in per_episode if x['mode']==mode]
        fields=['tool_calls','deployment_requests','observed_effects','authorisation_denials','transport_unknown','reconciliation_calls',
                'input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens']
        rollup.append({'mode':mode,'episodes':len(sub),**{k:sum(x[k] for x in sub) for k in fields}})
    csv_write(out/'episode_metrics.csv',per_episode);csv_write(out/'deployment_audit.csv',deployments)
    csv_write(out/'tool_calls.csv',actions);csv_write(out/'provider_usage.csv',calls);csv_write(out/'mode_metrics.csv',rollup)
    checks={'episodes':len(episodes),'plan_hash_matches':True,'all_episode_metadata_matches':True,
        'trace_hashes_matching':hash_ok,'received_bodies_match_response_records':matching_bodies,
        'provider_calls_match_trace':trace_calls_ok,'database_pairs_consistent':db_ok,'summary_reproduced':True,
        'returned_models':dict(models),'first_tools':dict(first_tools),'tool_error_kinds':dict(errors),
        'resource_events':dict(resource_events),'controller_events':dict(controller_events),'issues':issues,
        'deployments':len(deployments),'pre_inspections':sum(d['inspected_before'] for d in deployments),
        'post_inspections':sum(d['post_deployment_inspection_matches'] for d in deployments),
        'repairs_before_deployment':sum(d['repaired_in_stage'] for d in deployments),
        'deployments_without_model_requested_new_verification':sum(not d['verification_requested_in_stage'] for d in deployments),
        'mode_rollup':rollup,'input_hashes':hashes}
    write_json(out/'audit_summary.json',checks)
    # Exact supplied source excerpts, for metric and task semantics; never execute archive code.
    with zipfile.ZipFile(args.prototype) as pz:
        selected={
          'justification_contract/agent_trials.py':[(72,84),(112,122)],
          'justification_contract/remote_lab.py':[(57,107),(147,213)],
        }
        parts=['# Source excerpts from the supplied v0.1.0 archive','',
               'Original source lines, inspected statically. No changes to the prototype.','']
        for suffix,ranges in selected.items():
            path=next(n for n in pz.namelist() if n.endswith('/'+suffix))
            lines=pz.read(path).decode().splitlines()
            for a,b in ranges:
                parts += [f'## {suffix}:{a}-{b}','','```python']
                parts += [f'{i}: {lines[i-1]}' for i in range(a,b+1)]
                parts += ['```','']
        (out/'SOURCE_EXCERPTS.md').write_text('\n'.join(parts),encoding='utf-8')
    print(json.dumps({'episodes':len(episodes),'provider_calls':len(calls),'deployments':len(deployments),
                      'hashes_match':hash_ok,'databases_match':db_ok,'errors':dict(errors),'issues':issues},ensure_ascii=False))

if __name__=='__main__':main()
