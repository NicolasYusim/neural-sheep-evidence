"""Trusted authority-to-resource adapter. Persistent outbox, no cross-DB transaction.

Callers must route evidence/ACL/hold changes through this adapter while external
execution tickets exist. Direct administrative mutation of the core bypasses this
protocol and is outside its guarantee. No network method is exposed to the model.
"""
from __future__ import annotations

import json
import time
from typing import Any

from .engine import Controller
from .model import ContractError, canonical, digest
from .remote import Credentials, HttpClient, PROTOCOL, RemoteRejected, sign_payload, verify_payload

SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_channels(
 target TEXT PRIMARY KEY, generation INTEGER NOT NULL, acknowledged INTEGER NOT NULL,
 phase TEXT NOT NULL, intent TEXT NOT NULL, command_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS external_tickets(
 permit_id TEXT NOT NULL, generation INTEGER NOT NULL, envelope TEXT NOT NULL,
 PRIMARY KEY(permit_id,generation));
CREATE TABLE IF NOT EXISTS external_receipts(
 operation_id TEXT PRIMARY KEY, permit_id TEXT NOT NULL, receipt TEXT NOT NULL);
"""


class RemoteAuthority:
    def __init__(self, controller: Controller, url: str, credentials: Credentials,
                 target: str = 'production/api-service', *, lease_seconds: float = 2.0):
        self.c, self.target, self.credentials = controller, target, credentials
        if not 0 < lease_seconds <= 5:
            raise ValueError('lease_seconds must be in (0, 5]')
        self.lease_seconds = lease_seconds
        self.admin = HttpClient(url, credentials.admin_token)
        self.worker = HttpClient(url, credentials.executor_token)
        self.c.db.executescript(SCHEMA)

    def channel(self) -> dict[str, Any]:
        with self.c.store.lock:
            row = self.c.db.execute('SELECT * FROM remote_channels WHERE target=?',(self.target,)).fetchone()
            return dict(row) if row else {'phase': 'uninitialised', 'generation': 0, 'acknowledged': 0}

    def bootstrap(self) -> dict[str, Any]:
        with self.c.store.transaction():
            row=self.c.db.execute('SELECT * FROM remote_channels WHERE target=?',(self.target,)).fetchone()
            if not row:
                self.c.db.execute('INSERT INTO remote_channels VALUES(?,1,0,?,?,?)',
                                  (self.target,'pending',canonical({'kind':'bootstrap'}),'fence-1'))
        if self.channel()['phase'] == 'pending':
            return self.flush()
        self.heartbeat()
        return self.channel()

    def _apply(self, intent: dict[str, Any]) -> None:
        kind=intent['kind']
        if kind == 'bootstrap': return
        if kind == 'basis': self.c.change_basis(intent['key'], intent['validity'], intent['reason'])
        elif kind == 'hold': self.c.suspend_permit(intent['permit_id'], intent['reason'], hold_id=intent['hold_id'])
        elif kind == 'permit': self.c.revoke_permit(intent['permit_id'], intent['reason'])
        elif kind == 'acl': self.c.remove_acl(intent['executor'], intent['action'], intent['target'])
        else: raise ContractError('Unsupported remote authority mutation')

    def mutate(self, intent: dict[str, Any]) -> dict[str, Any]:
        """Durably mark pending BEFORE mutation; ACK is the remote boundary.

        A crash between these transactions is recovered by flush(). Pending state
        blocks new ticket issuance and lease renewal. Already-issued tickets may
        commit until the remote fence or the previously granted lease expires.
        """
        with self.c.store.lock:
            with self.c.store.transaction():
                current=self.channel()
                if current['phase'] != 'ready':
                    raise ContractError('Resolve the pending remote fence before another mutation')
                generation=current['generation']+1
                self.c.db.execute('UPDATE remote_channels SET generation=?,phase=?,intent=?,command_id=? WHERE target=?',
                    (generation,'pending',canonical(intent),f'fence-{generation}',self.target))
                self.c._event('remote_withdrawal_pending', self.target, {'generation':generation,'intent':intent})
            self._apply(intent)
            # A failed flush deliberately leaves durable pending state.
            return self.flush()

    def flush(self) -> dict[str, Any]:
        with self.c.store.lock:
            current=self.channel()
            if current['phase'] == 'uninitialised': raise ContractError('No remote outbox')
            if current['phase'] == 'ready':
                return current
            # Idempotent application tolerates restart after applying but before ACK.
            self._apply(json.loads(current['intent']))
            ack=self.admin.post('/control/fence',{'generation':current['generation'],'command_id':current['command_id']})
            if ack['generation'] != current['generation'] or ack['current_generation'] != current['generation']:
                raise ContractError('Resource is ahead of this authority; reconcile the authority, do not roll the fence back')
            with self.c.store.transaction():
                self.c.db.execute('UPDATE remote_channels SET acknowledged=?,phase=? WHERE target=?',
                                  (current['generation'],'ready',self.target))
                self.c._event('remote_withdrawal_acknowledged', self.target, ack)
            self.heartbeat()
            return self.channel()

    def heartbeat(self) -> dict[str, Any]:
        with self.c.store.lock:
            current=self.channel()
            if current['phase'] != 'ready' or current['generation'] != current['acknowledged']:
                raise ContractError('No lease renewal while remote withdrawal is pending')
            return self.admin.post('/control/lease', {'generation':current['generation'],'lease_seconds':self.lease_seconds})

    def observe_resource(self) -> dict[str, Any]:
        state=self.worker.post('/v1/state',{})
        with self.c.store.transaction():
            # A local observation/mirror, not the simulated effect of execute().
            self.c.db.execute('UPDATE resources SET version=?,data=? WHERE target=?',
                (state['version'],canonical({'artifact_digest':state['artifact_digest'],
                                            'config_version':state['config_version']}),self.target))
            self.c._event('remote_resource_observed',self.target,{'version':state['version']})
        return state

    def ticket(self, permit_id: str, executor_id: str) -> dict[str, Any]:
        with self.c.store.lock:
            captured=self.channel()
            if captured['phase'] != 'ready':
                raise ContractError('Remote withdrawal is pending; dispatch is disabled')
            grant=self.c.prepare_external(permit_id,executor_id)
            if grant['target'] != self.target or executor_id != self.credentials.executor_id:
                raise ContractError('Permit does not belong to this fixed resource adapter')
            self.heartbeat()
            current=self.channel()
            if current['phase']!='ready' or current['generation']!=captured['generation']:
                raise ContractError('Authority generation changed during dispatch validation')
            remaining=grant['expires_at']-self.c.clock.now()
            lifetime=min(self.lease_seconds,remaining)
            if lifetime <= 0: raise ContractError('Dispatch lifetime exhausted')
            now=time.time()
            body={k:grant[k] for k in ('executor_id','operation_id','idempotency_key','action','target',
                                      'artifact_digest','parameters','policy_version','requires','expected_resource_version')}
            body.update(protocol=PROTOCOL,authority_id=self.credentials.authority_id,permit_id=permit_id,
                        generation=current['generation'],issued_at=now,expires_at=now+lifetime)
            envelope=sign_payload(body,self.credentials.ticket_key)
            with self.c.store.transaction():
                self.c.db.execute('INSERT OR REPLACE INTO external_tickets VALUES(?,?,?)',
                                  (permit_id,current['generation'],canonical(envelope)))
                self.c._event('external_ticket_issued',permit_id,{'generation':current['generation'],
                                                               'expires_at':body['expires_at']})
            return envelope

    def _accept_receipt(self, envelope: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
        t=verify_payload(envelope,self.credentials.ticket_key)
        if 'receipt' not in reply: return reply
        receipt=verify_payload(reply['receipt'],self.credentials.receipt_key)
        intent={k:t[k] for k in ('authority_id','executor_id','operation_id','action','target','artifact_digest','parameters')}
        if (receipt['operation_id'] != t['operation_id'] or receipt['executor_id'] != t['executor_id']
                or receipt['target'] != t['target'] or receipt['intent_digest'] != digest(intent)):
            raise ContractError('Remote receipt does not match intended operation')
        with self.c.store.transaction():
            self.c.db.execute('INSERT OR IGNORE INTO external_receipts VALUES(?,?,?)',
                              (t['operation_id'],t['permit_id'],canonical(reply['receipt'])))
            for row in self.c.db.execute('SELECT id,status FROM permits WHERE operation_id=?', (t['operation_id'],)).fetchall():
                if row['status'] in ('authorized','suspended'):
                    self.c._permit_status(row['id'],'consumed','remote receipt confirmed; outcome not yet verified')
            permit = self.c.db.execute('SELECT status FROM permits WHERE id=?',(t['permit_id'],)).fetchone()
            if permit and permit['status'] not in ('authorized','consumed'):
                self.c._event('external_effect_requires_review', t['operation_id'],
                              {'permit_status':permit['status'], 'receipt':receipt})
            self.c._event('external_receipt_observed',t['operation_id'],receipt)
        return reply

    def execute(self, envelope: dict[str, Any]) -> dict[str, Any]:
        return self._accept_receipt(envelope,self.worker.post('/v1/execute',envelope))

    def reconcile(self, envelope: dict[str, Any]) -> dict[str, Any]:
        return self._accept_receipt(envelope,self.worker.post('/v1/receipt',envelope))
