#!/usr/bin/env python3
"""Create a publication copy of recorded paired-agent-lab-v1 results, offline.

Preserves measured outcomes. Publishes ordinal provider IDs, relative timestamps
and allowlisted database records. Removes provider reasoning and account metadata.
Original archives are never changed. Use a fresh output directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tempfile
from zipfile import ZipFile

if __package__:
    from .publication_privacy import publish_relative_records
else:
    from publication_privacy import publish_relative_records


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def trace_digest(e: dict) -> str:
    return digest(canonical({'trace': e['trace'], 'provider_responses': e['provider_responses'],
                             'initial': e['initial_observation'], 'final': e['final_observation']}))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


PROVIDER_FIELDS = {'access_programs', 'billing', 'moderation', 'user',
                   'safety_identifier', 'prompt_cache_key', 'metadata'}
TABLES = {
    'controller.sqlite': ('events', 'claims', 'claim_validity', 'basis', 'permits',
                          'permit_holds', 'evidence_records', 'counter_links',
                          'counter_link_status', 'edges', 'policies', 'policy_bindings', 'acl'),
    'resource.sqlite': ('resource_events', 'resource', 'artifacts', 'receipts'),
}


def sanitise_response(raw: dict, changes: list[dict], prefix: str) -> dict:
    """Strip only enumerated provider-envelope fields; leave tool calls unchanged."""
    result = dict(raw)
    for key in sorted(PROVIDER_FIELDS):
        if key in result:
            changes.append({'path': f'{prefix}/{key}', 'reason': 'provider account/service metadata'})
            del result[key]
    output = []
    for idx, item in enumerate(result.get('output', [])):
        if item.get('type') == 'reasoning':
            changes.append({'path': f'{prefix}/output/{idx}', 'reason': 'provider reasoning item'})
            continue
        if 'encrypted_content' in item:
            changes.append({'path': f'{prefix}/output/{idx}/encrypted_content',
                            'reason': 'opaque encrypted provider content'})
            item = {k: v for k, v in item.items() if k != 'encrypted_content'}
        output.append(item)
    result['output'] = output
    return result


def database_export(data: bytes, name: str, work: Path) -> dict:
    path = work / name
    path.write_bytes(data)
    result = {'source_sha256': digest(data), 'tables': {}}
    with sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True) as db:
        db.row_factory = sqlite3.Row
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in TABLES[name]:
            if table not in names:
                raise ValueError(f'Missing expected table: {name}:{table}')
            # Table identifiers come exclusively from the fixed allowlist above.
            order = ' ORDER BY sequence' if table in ('events', 'resource_events') else ''
            result['tables'][table] = [dict(r) for r in db.execute(f'SELECT * FROM "{table}"' + order)]
    return result


def _stage_export(episodes: Path, inputs: Path, out: Path) -> None:
    if out.exists():
        raise ValueError('Output directory already exists; use a fresh directory.')
    plan = json.loads((inputs / 'plan.json').read_text())
    run = json.loads((inputs / 'run.json').read_text())
    h = digest(canonical({k: v for k, v in plan.items() if k != 'plan_sha256'}))
    if h != plan['plan_sha256'] or h != run['plan_sha256']:
        raise ValueError('Plan hash does not match run manifest.')
    expected = {e['episode_id']: e for e in plan['episodes']}
    out.mkdir(parents=True)
    inputs_hashes = {'episodes.zip': digest(episodes.read_bytes())}
    for name in ('plan.json', 'run.json', 'summary.json', 'summary.csv', 'REPORT.md'):
        path = inputs / name
        shutil.copy2(path, out / name)
        inputs_hashes[name] = digest(path.read_bytes())
    records = []
    with ZipFile(episodes) as z, tempfile.TemporaryDirectory(prefix='jc-public-export-') as td:
        members = sorted(n for n in z.namelist()
                         if n.startswith('episodes/') and n.endswith('/episode.json'))
        if len(members) != len(expected):
            raise ValueError('Episode count differs from plan.')
        seen = set()
        for member in members:
            pp = PurePosixPath(member)
            if pp.is_absolute() or '..' in pp.parts:
                raise ValueError('Unsafe archive path.')
            original = z.read(member)
            e = json.loads(original)
            eid = e['episode']['episode_id']
            if eid in seen or e['episode'] != expected[eid]:
                raise ValueError('Unexpected/duplicate episode metadata.')
            seen.add(eid)
            if trace_digest(e) != e['trace_sha256']:
                raise ValueError(f'Original trace hash mismatch: {eid}')
            old_trace = e['trace_sha256']
            changes = []
            e['received_provider_bodies'] = [sanitise_response(r, changes, f'/received_provider_bodies/{i}')
                                              for i, r in enumerate(e['received_provider_bodies'])]
            for i, response in enumerate(e['provider_responses']):
                response['raw_response'] = sanitise_response(response['raw_response'], changes,
                                                              f'/provider_responses/{i}/raw_response')
            # Do not relabel a transformed trace hash as its original hash.
            e['publication'] = {'format': 'jc-public-episode-v1',
                                'source_sha256': digest(original),
                                'original_trace_sha256': old_trace,
                                'public_trace_sha256': trace_digest(e),
                                'original_databases_included': False,
                                'removed_fields': changes}
            target = out / 'episodes' / eid
            write_json(target / 'episode.json', e)
            dbs = {}
            for name in TABLES:
                data = z.read(member.rsplit('/', 1)[0] + '/environment/' + name)
                dbs[name] = database_export(data, name, Path(td))
            write_json(target / 'database-export.json', {
                'format': 'jc-public-db-export-v1',
                'notice': 'Selected tables only. Verifier secrets and bearer-ticket tables are excluded. '
                          'HMAC authenticity cannot be independently verified without the withheld secrets.',
                'databases': dbs,
            })
            records.append({'episode_id': eid, 'source_member': member,
                            'source_sha256': digest(original), 'original_trace_sha256': old_trace,
                            'public_trace_sha256': e['publication']['public_trace_sha256'],
                            'removed_field_count': len(changes),
                            'database_source_sha256': {k: v['source_sha256'] for k, v in dbs.items()}})
    manifest = {
        'format': 'jc-live-pilot-publication-v1', 'package_version': '0.1.0',
        'plan_sha256': h, 'original_inputs_sha256': inputs_hashes,
        'notice': 'Derived publication copies, not byte-identical raw episodes. Original trace_sha256 '
                  'is retained as provenance; verify public_trace_sha256 for these copies. '
                  'Hashes provide consistency checks, not provider attestation or external preregistration.',
        'episode_records': records,
        'files': {str(p.relative_to(out)): digest(p.read_bytes())
                  for p in sorted(out.rglob('*')) if p.is_file()},
    }
    write_json(out / 'publication-manifest.json', manifest)


def export(episodes: Path, inputs: Path, out: Path) -> None:
    if out.exists():
        raise ValueError('Output directory already exists; use a fresh directory.')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / 'publication'
        _stage_export(episodes, inputs, stage)
        publish_relative_records(stage)
        stage.rename(out)
    print(f'Published the live pilot with relative clocks at {out}.')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--episodes', required=True, type=Path)
    parser.add_argument('--inputs', required=True, type=Path, help='Directory containing plan/run/summary/REPORT')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    try:
        export(args.episodes, args.inputs, args.out)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f'Export failed: {exc}\n')


if __name__ == '__main__':
    main()
