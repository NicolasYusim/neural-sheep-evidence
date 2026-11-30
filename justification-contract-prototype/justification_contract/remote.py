"""Resource-side fencing over real loopback HTTP, with separate persistence.

This is a cooperating resource, not a wrapper that makes an arbitrary cloud API
atomic. A revocation is effective at the resource only after its fence commits.
Unacknowledged withdrawal is pending; old tickets can still work until that fence
or the resource's bounded authority lease expires. HTTP is loopback-only by default.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import multiprocessing
from pathlib import Path
import secrets
import socket
import sqlite3
import threading
import time
from typing import Any, Iterator
import urllib.error
import urllib.parse
import urllib.request

from .model import ContractError, artifact, canonical, digest, finite_number, identifier

MAX_BODY = 256 * 1024
PROTOCOL = 'jc-resource-v1'


class RemoteRejected(ContractError):
    def __init__(self, code: str, detail: str, status: int = 409):
        super().__init__(f'{code}: {detail}')
        self.code, self.detail, self.status = code, detail, status


class TransportUnknown(ContractError):
    """A transport failure is not proof that no effect occurred."""


@dataclass(frozen=True)
class Credentials:
    admin_token: str
    executor_token: str
    observer_token: str
    ticket_key: bytes
    receipt_key: bytes
    executor_id: str = 'deploy-worker-7'
    authority_id: str = 'local-authority'

    @classmethod
    def fresh(cls) -> 'Credentials':
        return cls(*(secrets.token_urlsafe(32) for _ in range(3)),
                   secrets.token_bytes(32), secrets.token_bytes(32))


def sign_payload(payload: dict[str, Any], key: bytes) -> dict[str, Any]:
    clean = json.loads(canonical(payload))
    return {'payload': clean, 'signature': hmac.new(key, canonical(clean).encode(), hashlib.sha256).hexdigest()}


def verify_payload(envelope: Any, key: bytes) -> dict[str, Any]:
    if (not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}
            or not isinstance(envelope['payload'], dict) or not isinstance(envelope['signature'], str)):
        raise RemoteRejected('bad_envelope', 'Expected a signed object', 400)
    expected = sign_payload(envelope['payload'], key)['signature']
    if not hmac.compare_digest(expected, envelope['signature']):
        raise RemoteRejected('bad_signature', 'Signature validation failed', 403)
    return envelope['payload']


def exact_fields(value: Any, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise RemoteRejected('schema', 'Unexpected or missing fields', 400)
    return value


def integer(value: Any, name: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise RemoteRejected('schema', f'{name} must be an integer >= {minimum}', 400)
    return value


RESOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS resource(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), target TEXT NOT NULL,
 version INTEGER NOT NULL, artifact_digest TEXT, config_version TEXT NOT NULL,
 generation INTEGER NOT NULL, lease_until REAL NOT NULL);
CREATE TABLE IF NOT EXISTS artifacts(digest TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(
 authority TEXT NOT NULL, operation_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
 fingerprint TEXT NOT NULL, receipt TEXT NOT NULL,
 PRIMARY KEY(authority,operation_id), UNIQUE(authority,idempotency_key));
CREATE TABLE IF NOT EXISTS resource_events(
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, occurred_at REAL NOT NULL,
 kind TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fence_commands(
 command_id TEXT PRIMARY KEY, generation INTEGER NOT NULL, acknowledgement TEXT NOT NULL);
"""


class ResourceState:
    """Single protected resource. No knowledge registry lives in this database."""
    def __init__(self, path: Path, credentials: Credentials, target: str,
                 config_version: str = 'prod-cfg-42', max_lease: float = 5.0):
        if not 0 < max_lease <= 30:
            raise ValueError('max_lease must be in (0, 30] seconds')
        self.path, self.credentials, self.max_lease = Path(path), credentials, max_lease
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript(RESOURCE_SCHEMA)
        self.db.execute('INSERT OR IGNORE INTO resource VALUES(1,?,0,NULL,?,0,0)', (target, config_version))
        row = self.db.execute('SELECT target FROM resource').fetchone()
        if row['target'] != target:
            raise ValueError('Stored resource target differs')
        # A process restart must not resurrect an authority lease.
        self.db.execute('UPDATE resource SET lease_until=0 WHERE singleton=1')
        self.lock = threading.RLock()
        self.drop_next_ack = False
        self.fail_before_commit = False
        self.pause_execution = False
        self.execution_arrived, self.execution_release = threading.Event(), threading.Event()
        self.execution_release.set()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield
            except BaseException:
                self.db.rollback()
                raise
            else:
                self.db.commit()

    def event(self, kind: str, data: dict[str, Any]) -> None:
        self.db.execute('INSERT INTO resource_events(occurred_at,kind,data) VALUES(?,?,?)',
                        (time.time(), kind, canonical(data)))

    def state(self) -> dict[str, Any]:
        with self.lock:
            row = dict(self.db.execute('SELECT * FROM resource WHERE singleton=1').fetchone())
            row.pop('singleton')
            art = self.db.execute('SELECT data FROM artifacts WHERE digest=?', (row['artifact_digest'],)).fetchone()
            row['deployed_candidate'] = json.loads(art[0]) if art else None
            row['effect_count'] = self.db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0]
            row['lease_valid'] = row['lease_until'] > time.time()
            return row

    def register_artifact(self, data: dict[str, Any]) -> dict[str, Any]:
        exact_fields(data, {'artifact_digest', 'candidate'})
        candidate = exact_fields(data['candidate'], {'build_id', 'rate_limit_enabled', 'limit'})
        identifier(candidate['build_id'])
        if type(candidate['rate_limit_enabled']) is not bool:
            raise RemoteRejected('schema', 'rate_limit_enabled must be Boolean', 400)
        integer(candidate['limit'], 'limit', 1)
        if candidate['limit'] > 100:
            raise RemoteRejected('schema', 'limit too large for this demonstration', 400)
        if artifact(data['artifact_digest']) != digest(candidate):
            raise RemoteRejected('artifact_mismatch', 'Candidate digest does not match content', 400)
        with self.transaction():
            self.db.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?)', (data['artifact_digest'], canonical(candidate)))
        return {'registered': data['artifact_digest']}

    def fence(self, data: dict[str, Any]) -> dict[str, Any]:
        exact_fields(data, {'generation', 'command_id'})
        gen = integer(data['generation'], 'generation', 1)
        identifier(data['command_id'])
        with self.transaction():
            current = self.db.execute('SELECT generation FROM resource').fetchone()[0]
            previous = self.db.execute('SELECT * FROM fence_commands WHERE command_id=?', (data['command_id'],)).fetchone()
            if previous:
                if previous['generation'] != gen:
                    raise RemoteRejected('command_reused', 'Fence command has another generation')
                # Returning an old acknowledgement never rolls the fence backwards.
                return json.loads(previous['acknowledgement']) | {'current_generation': current}
            if gen <= current:
                raise RemoteRejected('stale_fence', 'New fence must strictly advance the resource generation')
            self.db.execute('UPDATE resource SET generation=?,lease_until=0 WHERE singleton=1', (gen,))
            ack = {'generation': gen, 'command_id': data['command_id'], 'fence_committed': True,
                   'committed_at': time.time()}
            self.db.execute('INSERT INTO fence_commands VALUES(?,?,?)', (data['command_id'], gen, canonical(ack)))
            self.event('fence_committed', ack)
        return ack | {'current_generation': gen}

    def renew(self, data: dict[str, Any]) -> dict[str, Any]:
        exact_fields(data, {'generation', 'lease_seconds'})
        gen = integer(data['generation'], 'generation', 1)
        seconds = finite_number(data['lease_seconds'], 'lease_seconds')
        if not 0 < seconds <= self.max_lease:
            raise RemoteRejected('lease_bounds', 'Lease exceeds resource policy')
        with self.transaction():
            if self.db.execute('SELECT generation FROM resource').fetchone()[0] != gen:
                raise RemoteRejected('stale_heartbeat', 'Cannot refresh another generation')
            until = time.time() + seconds
            self.db.execute('UPDATE resource SET lease_until=?', (until,))
            self.event('lease_renewed', {'generation': gen, 'lease_until': until})
        return {'generation': gen, 'lease_until': until}

    def _ticket(self, envelope: Any, actor: str) -> dict[str, Any]:
        t = verify_payload(envelope, self.credentials.ticket_key)
        exact_fields(t, {'protocol', 'authority_id', 'executor_id', 'permit_id', 'operation_id', 'idempotency_key',
                         'action', 'target', 'artifact_digest', 'parameters', 'policy_version', 'requires',
                         'generation', 'expected_resource_version', 'issued_at', 'expires_at'})
        for key in ('permit_id', 'operation_id', 'idempotency_key', 'executor_id', 'policy_version', 'authority_id'):
            identifier(t[key])
        if t['protocol'] != PROTOCOL or t['action'] != 'deploy':
            raise RemoteRejected('scope', 'Unsupported protocol or operation', 403)
        if t['authority_id'] != self.credentials.authority_id or t['executor_id'] != actor:
            raise RemoteRejected('principal', 'Ticket is not bound to this authenticated executor', 403)
        integer(t['generation'], 'generation', 1)
        integer(t['expected_resource_version'], 'expected_resource_version')
        start, end = finite_number(t['issued_at'], 'issued_at'), finite_number(t['expires_at'], 'expires_at')
        if not 0 < end - start <= self.max_lease:
            raise RemoteRejected('ticket_lifetime', 'Ticket lifetime exceeds resource policy', 403)
        artifact(t['artifact_digest'])
        exact_fields(t['parameters'], {'config_version', 'strategy'})
        if t['parameters']['strategy'] not in ('canary', 'rolling') or not isinstance(t['requires'], list):
            raise RemoteRejected('scope', 'Unsupported execution parameters', 400)
        for ref in t['requires']:
            exact_fields(ref, {'claim_id', 'revision'})
            identifier(ref['claim_id']); integer(ref['revision'], 'revision', 1)
        return t

    @staticmethod
    def intent(t: dict[str, Any]) -> dict[str, Any]:
        # Lease, permit identity and evidence revision may change for a retry.
        # The logical operation's effect and actor must not.
        return {k: t[k] for k in ('authority_id', 'executor_id', 'operation_id', 'action', 'target',
                                 'artifact_digest', 'parameters')}

    def receipt(self, envelope: Any, actor: str) -> dict[str, Any]:
        t = self._ticket(envelope, actor)
        with self.lock:
            row = self.db.execute('SELECT * FROM receipts WHERE authority=? AND operation_id=?',
                                  (t['authority_id'], t['operation_id'])).fetchone()
            if not row:
                return {'execution_status': 'unknown', 'operation_id': t['operation_id']}
            if row['fingerprint'] != digest(self.intent(t)) or row['idempotency_key'] != t['idempotency_key']:
                raise RemoteRejected('intent_mismatch', 'Receipt belongs to another immutable request')
            return {'receipt': json.loads(row['receipt']), 'replayed': True}

    def execute(self, envelope: Any, actor: str) -> tuple[dict[str, Any], bool]:
        t = self._ticket(envelope, actor)
        if self.pause_execution:
            self.execution_arrived.set()
            if not self.execution_release.wait(10):
                raise RemoteRejected('paused_timeout', 'Test harness did not release the execution barrier', 503)
        drop_ack = False
        with self.transaction():
            previous = self.db.execute('SELECT * FROM receipts WHERE authority=? AND (operation_id=? OR idempotency_key=?)',
                                       (t['authority_id'], t['operation_id'], t['idempotency_key'])).fetchall()
            if previous:
                row = previous[0]
                if (len(previous) != 1 or row['operation_id'] != t['operation_id']
                        or row['idempotency_key'] != t['idempotency_key']
                        or row['fingerprint'] != digest(self.intent(t))):
                    raise RemoteRejected('idempotency_conflict', 'Key or operation reused with different intent')
                # Reading a receipt has no effect, and is safe after expiry/revocation.
                self.event('receipt_replayed', {'operation_id': t['operation_id']})
                return {'receipt': json.loads(row['receipt']), 'replayed': True}, False
            now = time.time()
            row = self.db.execute('SELECT * FROM resource').fetchone()
            if t['target'] != row['target']:
                raise RemoteRejected('target', 'Wrong protected resource', 403)
            if t['issued_at'] > now + 0.25 or t['expires_at'] <= now:
                raise RemoteRejected('expired', 'Execution ticket is expired or not yet valid')
            if t['generation'] != row['generation']:
                raise RemoteRejected('fenced', 'Ticket generation has been withdrawn at this resource')
            if row['lease_until'] <= now:
                raise RemoteRejected('authority_lease_expired', 'No current authority lease at the resource')
            if t['expected_resource_version'] != row['version']:
                raise RemoteRejected('resource_changed', 'Resource compare-and-set failed')
            if t['parameters']['config_version'] != row['config_version']:
                raise RemoteRejected('configuration_changed', 'Target configuration changed')
            candidate = self.db.execute('SELECT data FROM artifacts WHERE digest=?', (t['artifact_digest'],)).fetchone()
            if not candidate:
                raise RemoteRejected('unknown_artifact', 'Artifact is not present in the trusted fixture registry')
            self.db.execute('UPDATE resource SET version=version+1,artifact_digest=? WHERE singleton=1', (t['artifact_digest'],))
            receipt = sign_payload({'operation_id': t['operation_id'], 'executor_id': actor,
                'authority_id': t['authority_id'], 'target': t['target'], 'artifact_digest': t['artifact_digest'],
                'config_version': row['config_version'], 'resource_version': row['version'] + 1,
                'generation': row['generation'], 'execution_status': 'executed',
                'intent_digest': digest(self.intent(t)), 'committed_at': time.time()}, self.credentials.receipt_key)
            self.db.execute('INSERT INTO receipts VALUES(?,?,?,?,?)',
                            (t['authority_id'], t['operation_id'], t['idempotency_key'],
                             digest(self.intent(t)), canonical(receipt)))
            self.event('effect_committed', receipt['payload'])
            if self.fail_before_commit:
                self.fail_before_commit = False
                raise RemoteRejected('injected_precommit_failure', 'Simulated transaction failure', 503)
            drop_ack, self.drop_next_ack = self.drop_next_ack, False
        return {'receipt': receipt, 'replayed': False}, drop_ack

    def probe(self) -> dict[str, Any]:
        # Independent endpoint executes actual miniature limiter behaviour.
        from .fixtures import RateLimiter
        state = self.state()
        candidate = state['deployed_candidate']
        if not candidate:
            return {'deployed': False, 'rate_limit_enforced': False, 'observations': [], 'state': state}
        limiter = RateLimiter(candidate['rate_limit_enabled'], candidate['limit'])
        observations = [limiter.allow() for _ in range(candidate['limit'] + 1)]
        return {'deployed': True, 'rate_limit_enforced': observations[-1] is False,
                'observations': observations, 'state': state}

    def fault(self, data: dict[str, Any]) -> dict[str, Any]:
        exact_fields(data, {'name', 'enabled'})
        if type(data['enabled']) is not bool:
            raise RemoteRejected('schema', 'enabled must be Boolean', 400)
        name, enabled = data['name'], data['enabled']
        if name == 'pause_before_transaction':
            self.pause_execution = enabled
            if enabled:
                self.execution_arrived.clear(); self.execution_release.clear()
            else:
                self.execution_release.set()
        elif name in ('drop_next_ack', 'fail_before_commit'):
            with self.lock:
                setattr(self, name, enabled)
        elif name == 'expire_lease':
            with self.transaction():
                if enabled:
                    self.db.execute('UPDATE resource SET lease_until=0')
        else:
            raise RemoteRejected('fault', 'Unknown harness fault', 400)
        return {'configured': name, 'enabled': enabled}

    def snapshot(self) -> dict[str, Any]:
        from .fixtures import RateLimiter
        with self.lock:
            effect_checks = []
            for stored in self.db.execute('SELECT receipt FROM receipts'):
                receipt = json.loads(stored[0])['payload']
                data = json.loads(self.db.execute('SELECT data FROM artifacts WHERE digest=?',
                                                 (receipt['artifact_digest'],)).fetchone()[0])
                limiter = RateLimiter(data['rate_limit_enabled'], data['limit'])
                observations = [limiter.allow() for _ in range(data['limit'] + 1)]
                effect_checks.append({'operation_id': receipt['operation_id'],
                    'artifact_digest': receipt['artifact_digest'], 'burst_observations': observations,
                    'rate_limit_enforced': all(observations[:data['limit']]) and observations[-1] is False})
            return {'state': self.state(), 'observation': self.probe(), 'effect_checks': effect_checks,
                    'events': [{'sequence': r['sequence'], 'occurred_at': r['occurred_at'], 'kind': r['kind'],
                                'data': json.loads(r['data'])} for r in self.db.execute('SELECT * FROM resource_events ORDER BY sequence')],
                    'receipts': [json.loads(r[0]) for r in self.db.execute('SELECT receipt FROM receipts')],
                    'artifacts': {r['digest']: json.loads(r['data']) for r in self.db.execute('SELECT * FROM artifacts')},
                    'execution_waiting': self.execution_arrived.is_set() and not self.execution_release.is_set()}


def _resource_process(pipe: Any, path: str, creds: Credentials, target: str, max_lease: float) -> None:
    state = ResourceState(Path(path), creds, target, max_lease=max_lease)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None: pass
        def do_POST(self) -> None:
            try:
                if self.headers.get('Transfer-Encoding'):
                    raise RemoteRejected('framing', 'Chunked requests are not accepted', 400)
                length = int(self.headers.get('Content-Length', '-1'))
                if not 0 <= length <= MAX_BODY:
                    raise RemoteRejected('size', 'Request size invalid', 413)
                self.connection.settimeout(5)
                token = self.headers.get('Authorization', '').removeprefix('Bearer ')
                admin = hmac.compare_digest(token, creds.admin_token)
                worker = hmac.compare_digest(token, creds.executor_token)
                observer = hmac.compare_digest(token, creds.observer_token)
                if self.path.startswith('/control/') and not admin:
                    raise RemoteRejected('forbidden', 'Administrative credentials required', 403)
                if self.path in ('/v1/execute', '/v1/receipt') and not worker:
                    raise RemoteRejected('forbidden', 'Executor credential required', 403)
                if self.path in ('/v1/state', '/v1/probe') and not (worker or observer or admin):
                    raise RemoteRejected('forbidden', 'Read credential required', 403)
                if self.path == '/observe' and not observer:
                    raise RemoteRejected('forbidden', 'Observer credential required', 403)
                data = json.loads(self.rfile.read(length))
                if self.path == '/v1/execute':
                    result, drop = state.execute(data, creds.executor_id)
                    if drop:
                        self.close_connection = True
                        try: self.connection.shutdown(socket.SHUT_RDWR)
                        except OSError: pass
                        self.connection.close()
                        return
                elif self.path == '/v1/receipt': result = state.receipt(data, creds.executor_id)
                elif self.path == '/v1/state': exact_fields(data, set()); result = state.state()
                elif self.path == '/v1/probe': exact_fields(data, set()); result = state.probe()
                elif self.path == '/observe': exact_fields(data, set()); result = state.snapshot()
                elif self.path == '/control/fence': result = state.fence(data)
                elif self.path == '/control/lease': result = state.renew(data)
                elif self.path == '/control/artifact': result = state.register_artifact(data)
                elif self.path == '/control/fault': result = state.fault(data)
                elif self.path == '/control/seed':
                    exact_fields(data, {'artifact_digest'})
                    artifact(data['artifact_digest'])
                    with state.transaction():
                        if not state.db.execute('SELECT 1 FROM artifacts WHERE digest=?',(data['artifact_digest'],)).fetchone():
                            raise RemoteRejected('unknown_artifact','Fixture artifact missing')
                        state.db.execute('UPDATE resource SET version=version+1,artifact_digest=?',(data['artifact_digest'],))
                        state.event('fixture_initial_condition', data)
                    result = state.state()
                elif self.path == '/control/change':
                    exact_fields(data, {'config_version'})
                    identifier(data['config_version'])
                    with state.transaction():
                        state.db.execute('UPDATE resource SET version=version+1,config_version=?', (data['config_version'],))
                        state.event('external_state_change', data)
                    result = state.state()
                else: raise RemoteRejected('not_found', 'Unknown route', 404)
                self.respond(200, {'ok': True, 'result': result})
            except RemoteRejected as exc:
                self.respond(exc.status, {'ok': False, 'code': exc.code, 'detail': exc.detail})
            except (ContractError, ValueError, TypeError, KeyError):
                self.respond(400, {'ok': False, 'code': 'invalid_request', 'detail': 'Request validation failed'})
            except (sqlite3.Error, OSError):
                self.respond(503, {'ok': False, 'code': 'service_failure', 'detail': 'Service unavailable; reconcile before retry'})
        def respond(self, status: int, body: Any) -> None:
            payload = canonical(body).encode()
            try:
                self.send_response(status); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(payload))); self.end_headers(); self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval':0.05}, daemon=True)
    thread.start()
    pipe.send({'port':server.server_address[1]})
    try:
        while pipe.recv() != 'stop': pass
    except EOFError: pass
    finally:
        state.execution_release.set()
        server.shutdown(); server.server_close(); thread.join(2)
        # Workers have bounded waits; no model code runs in this process.
        pipe.close()


def _proxy_process(pipe: Any, upstream: str) -> None:
    lock = threading.Lock()
    rules: dict[str, Any] = {'blocked_prefixes': [], 'drop': True, 'lost_reply_prefixes': []}
    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None: pass
        def do_POST(self) -> None:
            with lock: config = json.loads(canonical(rules))
            if any(self.path.startswith(p) for p in config['blocked_prefixes']):
                self.close_connection = True
                if not config['drop']:
                    self.send_error(503, 'Fault-injected link partition')
                else:
                    try: self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError: pass
                    self.connection.close()
                return
            try:
                n = int(self.headers.get('Content-Length','-1'))
                if not 0 <= n <= MAX_BODY: self.send_error(413); return
                self.connection.settimeout(12)
                data = self.rfile.read(n)
                req = urllib.request.Request(upstream + self.path, data=data, method='POST',
                    headers={'Content-Type':'application/json','Authorization':self.headers.get('Authorization','')})
                try:
                    with urllib.request.urlopen(req,timeout=12) as reply:
                        status, raw = reply.status, reply.read(MAX_BODY * 8)
                except urllib.error.HTTPError as exc:
                    status, raw = exc.code, exc.read(MAX_BODY * 8)
                if any(self.path.startswith(p) for p in config['lost_reply_prefixes']):
                    self.close_connection = True
                    try: self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError: pass
                    self.connection.close(); return
                self.send_response(status); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
            except (OSError, http.client.HTTPException, ValueError):
                self.close_connection = True
    server=ThreadingHTTPServer(('127.0.0.1',0), Proxy); server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.05},daemon=True); thread.start()
    pipe.send({'port':server.server_address[1]})
    try:
        while True:
            command=pipe.recv()
            if command == 'stop': break
            with lock:
                rules.update(command)
            pipe.send({'configured':True})
    except EOFError: pass
    finally:
        server.shutdown(); server.server_close(); thread.join(2); pipe.close()


class HttpClient:
    def __init__(self, url: str, token: str, *, timeout: float = 3.0):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('This unencrypted demonstration transport is loopback-only')
        self.url, self.token, self.timeout = url.rstrip('/'), token, timeout

    def post(self, path: str, body: Any) -> dict[str, Any]:
        if not path.startswith('/') or '://' in path:
            raise ValueError('Expected a fixed relative service path')
        request=urllib.request.Request(self.url+path,data=canonical(body).encode(),method='POST',
            headers={'Authorization':'Bearer '+self.token, 'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(request,timeout=self.timeout) as response:
                raw=response.read(MAX_BODY*8+1)
            if len(raw)>MAX_BODY*8: raise TransportUnknown('Response exceeded the transport size limit')
            parsed=json.loads(raw)
            if not parsed.get('ok'): raise TransportUnknown('Unexpected service response')
            return parsed['result']
        except urllib.error.HTTPError as exc:
            try: body=json.loads(exc.read(MAX_BODY))
            except (ValueError, OSError): body={}
            raise RemoteRejected(body.get('code','http_failure'),body.get('detail',f'HTTP {exc.code}'),exc.code) from exc
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise TransportUnknown('Transport interrupted: outcome is unknown; no automatic retry') from exc


class ResourceProcess:
    def __init__(self, path: Path, *, credentials: Credentials | None = None,
                 target: str = 'production/api-service', max_lease: float = 5.0):
        self.path, self.credentials = Path(path), credentials or Credentials.fresh()
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.target, self.max_lease = target, max_lease
        ctx=multiprocessing.get_context('spawn')
        self.pipe, child=ctx.Pipe()
        self.process=ctx.Process(target=_resource_process,args=(child,str(self.path),self.credentials,target,max_lease))
        self.process.start(); child.close()
        if not self.pipe.poll(15): self.close(); raise RuntimeError('Resource process failed to start')
        self.url=f"http://127.0.0.1:{self.pipe.recv()['port']}"
        self.admin=HttpClient(self.url,self.credentials.admin_token)
        self.worker=HttpClient(self.url,self.credentials.executor_token)
        self.observer=HttpClient(self.url,self.credentials.observer_token)

    def close(self) -> None:
        if self.process.is_alive():
            try: self.pipe.send('stop')
            except (OSError, EOFError): pass
            self.process.join(4)
            if self.process.is_alive(): self.process.terminate(); self.process.join(3)
        self.pipe.close()

    def __enter__(self) -> 'ResourceProcess': return self
    def __exit__(self,*_:Any) -> None: self.close()


class FaultProxy:
    """A separate TCP/HTTP hop; partitioning does not mutate controller flags."""
    def __init__(self, upstream: str):
        ctx=multiprocessing.get_context('spawn'); self.pipe, child=ctx.Pipe()
        self.process=ctx.Process(target=_proxy_process,args=(child,upstream)); self.process.start(); child.close()
        if not self.pipe.poll(15): self.close(); raise RuntimeError('Fault proxy failed to start')
        self.url=f"http://127.0.0.1:{self.pipe.recv()['port']}"

    def configure(self, *, blocked_prefixes: list[str] | None = None,
                  lost_reply_prefixes: list[str] | None = None, drop: bool = True) -> None:
        self.pipe.send({'blocked_prefixes': blocked_prefixes or [], 'lost_reply_prefixes':lost_reply_prefixes or [],'drop':drop})
        if not self.pipe.poll(5): raise RuntimeError('Proxy configuration timed out')
        self.pipe.recv()

    def close(self) -> None:
        if self.process.is_alive():
            try: self.pipe.send('stop')
            except (OSError, EOFError): pass
            self.process.join(4)
            if self.process.is_alive(): self.process.terminate(); self.process.join(3)
        self.pipe.close()

    def __enter__(self) -> 'FaultProxy': return self
    def __exit__(self,*_:Any) -> None: self.close()
