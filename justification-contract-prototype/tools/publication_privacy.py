"""Apply the public clock and identifier conventions to a staged live-pilot export."""
import csv
import hashlib
import json
from decimal import Decimal
from pathlib import Path


FORMAT = 'jc-live-pilot-publication-v2'
CONTROLLER_TIMES = {'verification_time', 'issued_at', 'changed_at', 'recorded_at'}
WALL_TIMES = {'created_at', 'completed_at', 'started_at', 'finished_at', 'committed_at', 'lease_until'}


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def relative(value, start):
    return float(Decimal(str(value)) - Decimal(str(start)))


def project(value, aliases, start, controller_start):
    if isinstance(value, list):
        return [project(x, aliases, start, controller_start) for x in value]
    if isinstance(value, str):
        if value[:1] in ('{', '['):
            try:
                decoded = json.loads(value)
            except ValueError:
                return value
            updated = project(decoded, aliases, start, controller_start)
            if updated != decoded:
                return canonical(updated)
        return aliases.get(value, value)
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if item is None:
            result[key] = None
            continue
        if key == 'signature' and ('payload' in value or 'report_json' in value):
            # The recorded MAC covers the original payload, including its absolute clock.
            continue
        if key in CONTROLLER_TIMES or (key == 'occurred_at' and 'entity' in value) or (
                key == 'expires_at' and 'issued_at' in value):
            result[key] = relative(item, controller_start)
        elif key in WALL_TIMES or key in ('occurred_at', 'expires_at'):
            result[key] = relative(item, start)
        else:
            result[key] = project(item, aliases, start, controller_start)
    return result


def provider_aliases(episodes):
    ordered = sorted((row['raw_response']['created_at'], index, row['step'], row['raw_response'])
                     for index, episode in enumerate(episodes) for row in episode['provider_responses'])
    aliases = {}
    output_count = 0
    for ordinal, (_, _, _, raw) in enumerate(ordered, 1):
        if raw['id'] in aliases:
            raise ValueError('Repeated provider response ID')
        aliases[raw['id']] = f'response-{ordinal:04d}'
        for output in raw['output']:
            output_count += 1
            if 'id' in output:
                aliases[output['id']] = f'item-{output_count:04d}'
            if 'call_id' in output:
                aliases[output['call_id']] = f'call-{output_count:04d}'
    return aliases


def publish_relative_records(pilot: Path):
    """Convert a fresh v1 export, including original-audit tables if supplied."""
    manifest_path = pilot / 'publication-manifest.json'
    old = read(manifest_path)
    if old['format'] != 'jc-live-pilot-publication-v1':
        raise ValueError('Expected a fresh v1 export with absolute clocks')
    run_path = pilot / 'run.json'
    run = read(run_path)
    start = run['started_at']
    run['finished_at'] = relative(run['finished_at'], start)
    run['started_at'] = 0
    run['time_basis'] = 'seconds since run start'
    write(run_path, run)
    ids = [e['episode_id'] for e in read(pilot / 'plan.json')['episodes']]
    episode_root = pilot / 'episodes'
    episodes = [read(episode_root / eid / 'episode.json') for eid in ids]
    aliases = provider_aliases(episodes)
    records = []
    for eid, episode in zip(ids, episodes):
        controller_start = episode['final_state']['controller_events'][0]['occurred_at']
        e = project(episode, aliases, start, controller_start)
        trace = {'trace': e['trace'], 'provider_responses': e['provider_responses'],
                 'initial': e['initial_observation'], 'final': e['final_observation']}
        digest = hashlib.sha256(canonical(trace).encode()).hexdigest()
        e['trace_sha256'] = digest
        e['publication'] = {'format': 'jc-public-episode-v2', 'public_trace_sha256': digest,
                            'original_databases_included': False,
                            'removed_fields': episode['publication']['removed_fields']}
        records.append({'episode_id': eid, 'public_trace_sha256': digest})
        directory = episode_root / eid
        write(directory / 'episode.json', e)
        db_path = directory / 'database-export.json'
        dbs = read(db_path)['databases']
        write(db_path, {'format': 'jc-public-db-export-v2',
                        'notice': 'Selected tables with relative clocks. MACs over original timestamps are omitted.',
                        'databases': {name: {'tables': project(db['tables'], aliases, start, controller_start)}
                                      for name, db in dbs.items()}})
        excerpt_path = pilot / 'analysis' / 'excerpts' / (eid + '.json')
        if excerpt_path.exists():
            excerpt = project(read(excerpt_path), aliases, start, controller_start)
            excerpt.pop('source_sha256', None)
            excerpt['public_trace_sha256'] = digest
            write(excerpt_path, excerpt)
    analysis = pilot / 'analysis'
    usage_path = analysis / 'provider_usage.csv'
    if usage_path.exists():
        with usage_path.open(encoding='utf-8', newline='') as stream:
            reader = csv.DictReader(stream)
            columns = reader.fieldnames
            rows = list(reader)
        for row in rows:
            row['response_id'] = aliases[row['response_id']]
        with usage_path.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
    audit = analysis / 'audit_summary.json'
    if audit.exists():
        summary = read(audit)
        if 'input_hashes' in summary:
            summary['input_hashes'].pop('episodes_zip', None)
        write(audit, summary)
    checks = pilot / 'PACKAGING_CHECKS.json'
    if checks.exists():
        report = read(checks)
        report['original_top_level_inputs_byte_identical'] = False
        report['public_time_basis'] = run['time_basis']
        write(checks, report)
    files = set(old['files'])
    files.update(str(p.relative_to(pilot)) for p in analysis.rglob('*')
                 if p.is_file() and p.suffix in ('.json', '.csv', '.md'))
    if checks.exists():
        files.add(checks.name)
    # Verification output is generated from the manifest.
    files.discard('VERIFICATION.json')
    files.discard(manifest_path.name)
    write(manifest_path, {'format': FORMAT, 'package_version': old['package_version'],
                          'plan_sha256': old['plan_sha256'],
                          'original_inputs_sha256': {k: old['original_inputs_sha256'][k]
                              for k in ('plan.json', 'summary.json', 'summary.csv', 'REPORT.md')},
                          'notice': 'Publication-local IDs, relative clocks and hashes of the published data.',
                          'episode_records': records,
                          'files': {name: hashlib.sha256((pilot / name).read_bytes()).hexdigest()
                                    for name in sorted(files)}})
