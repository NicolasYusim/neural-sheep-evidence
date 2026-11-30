import json
from pathlib import Path
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
import unittest

from justification_contract.model import ContractError
from justification_contract.remote import (Credentials, FaultProxy, HttpClient, RemoteRejected, ResourceProcess,
    TransportUnknown, sign_payload, verify_payload)
from justification_contract.remote_authority import RemoteAuthority
from justification_contract.remote_demo import NETWORK_SCENARIOS, run_remote_scenario
from justification_contract.remote_lab import RemoteLab


class RemoteProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.lab=RemoteLab(Path(self.tmp.name),proxy=True)
    def tearDown(self):
        self.lab.close(); self.tmp.cleanup()
    def ticket(self):
        grant=self.lab.permit()
        return grant,self.lab.authority.ticket(grant['id'],'deploy-worker-7')

    def test_real_processes_and_distinct_databases(self):
        import os
        self.assertNotEqual(self.lab.resource.process.pid,os.getpid())
        self.assertNotEqual(self.lab.proxy.process.pid,self.lab.resource.process.pid)
        self.assertNotEqual(self.lab.f.store.path,str(self.lab.resource.path))
        self.assertTrue(self.lab.call('request_deployment',{})['ok'])
        self.assertTrue(self.lab.snapshot()['task_success'])
        self.assertEqual(self.lab.f.controller.metrics.resource_effects,0)

    def test_worker_cannot_mutate_fence_or_observe_private_audit(self):
        for path,data in [('/control/fence',{'generation':99,'command_id':'evil'}),('/observe',{})]:
            with self.assertRaises(RemoteRejected) as cm: self.lab.resource.worker.post(path,data)
            self.assertEqual(cm.exception.status,403)

    def test_observer_cannot_execute(self):
        _,t=self.ticket()
        with self.assertRaises(RemoteRejected): self.lab.resource.observer.post('/v1/execute',t)

    def test_forged_ticket_and_wrong_executor_are_rejected(self):
        _,t=self.ticket(); t['payload']['executor_id']='attacker'
        with self.assertRaises(RemoteRejected) as cm: self.lab.resource.worker.post('/v1/execute',t)
        self.assertEqual(cm.exception.code,'bad_signature')
        signed=sign_payload(t['payload'],self.lab.resource.credentials.ticket_key)
        with self.assertRaises(RemoteRejected) as cm: self.lab.resource.worker.post('/v1/execute',signed)
        self.assertEqual(cm.exception.code,'principal')

    def test_mismatched_request_key_cannot_duplicate_effect(self):
        _,t=self.ticket(); self.lab.authority.execute(t)
        body=t['payload']|{'idempotency_key':'new-key'}
        with self.assertRaises(RemoteRejected):
            self.lab.resource.worker.post('/v1/execute',sign_payload(body,self.lab.resource.credentials.ticket_key))
        self.assertEqual(self.lab.resource.observer.post('/observe',{})['state']['effect_count'],1)

    def test_atomic_concurrent_retries_one_effect(self):
        _,t=self.ticket()
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies=list(pool.map(lambda _:self.lab.resource.worker.post('/v1/execute',t),range(6)))
        self.assertEqual(sum(not r['replayed'] for r in replies),1)
        self.assertEqual(self.lab.resource.observer.post('/observe',{})['state']['effect_count'],1)

    def test_current_resource_version_is_checked_at_resource(self):
        _,t=self.ticket(); self.lab.resource.admin.post('/control/change',{'config_version':'prod-cfg-42'})
        with self.assertRaises(RemoteRejected) as cm: self.lab.authority.execute(t)
        self.assertEqual(cm.exception.code,'resource_changed')

    def test_old_heartbeat_cannot_reopen_fenced_generation(self):
        self.lab.authority.mutate({'kind':'basis','key':'basis:test-suite-v4','validity':'revoked','reason':'defect'})
        with self.assertRaises(RemoteRejected): self.lab.resource.admin.post('/control/lease',{'generation':1,'lease_seconds':2})
        with self.assertRaises(RemoteRejected): self.lab.resource.admin.post('/control/fence',{'generation':1,'command_id':'another-command'})

    def test_outbox_survives_reopening_authority(self):
        _,t=self.ticket(); self.lab.proxy.configure(blocked_prefixes=['/control/'])
        with self.assertRaises(TransportUnknown):
            self.lab.authority.mutate({'kind':'basis','key':'basis:test-suite-v4','validity':'revoked','reason':'defect'})
        from justification_contract.store import Store
        from justification_contract.engine import Controller
        from justification_contract.model import Mode
        path=self.lab.f.store.path
        self.lab.f.store.close()
        self.lab.f.store=Store(path)
        self.lab.f.controller=Controller(self.lab.f.store,Mode.D,self.lab.f.clock)
        other=RemoteAuthority(self.lab.f.controller,self.lab.proxy.url,self.lab.resource.credentials)
        self.lab.authority=other
        self.assertEqual(other.channel()['phase'],'pending')
        with self.assertRaises(ContractError): other.heartbeat()
        self.lab.proxy.configure(); other.flush()
        with self.assertRaises(RemoteRejected) as cm: other.execute(t)
        self.assertEqual(cm.exception.code,'fenced')

    def test_operator_hold_propagates_as_resource_fence(self):
        g,t=self.ticket()
        self.lab.authority.mutate({'kind':'hold','permit_id':g['id'],'hold_id':'incident','reason':'operator hold'})
        with self.assertRaises(RemoteRejected): self.lab.authority.execute(t)
        with self.assertRaises(ContractError): self.lab.authority.ticket(g['id'],'deploy-worker-7')
        self.assertEqual(self.lab.f.controller.permit(g['id'])['status'],'suspended')

    def test_reconciliation_after_revoke_is_read_only(self):
        _,t=self.ticket(); self.lab.authority.execute(t)
        self.lab.authority.mutate({'kind':'basis','key':'basis:test-suite-v4','validity':'revoked','reason':'later defect'})
        self.assertIn('receipt',self.lab.authority.reconcile(t))
        self.assertTrue(self.lab.authority.execute(t)['replayed'])
        self.assertEqual(self.lab.resource.observer.post('/observe',{})['state']['effect_count'],1)

    def test_lost_ack_requires_reconciliation(self):
        _,t=self.ticket(); self.lab.resource.admin.post('/control/fault',{'name':'drop_next_ack','enabled':True})
        with self.assertRaises(TransportUnknown): self.lab.authority.execute(t)
        self.assertIn('receipt',self.lab.authority.reconcile(t))
        self.assertTrue(self.lab.authority.execute(t)['replayed'])

    def test_restart_preserves_receipt_but_not_lease(self):
        _,t=self.ticket(); self.lab.authority.execute(t)
        path,creds=self.lab.resource.path,self.lab.resource.credentials
        self.lab.resource.close()
        self.lab.resource=ResourceProcess(path,credentials=creds)
        self.assertFalse(self.lab.resource.worker.post('/v1/state',{})['lease_valid'])
        self.assertTrue(self.lab.resource.worker.post('/v1/execute',t)['replayed'])
        self.assertEqual(self.lab.resource.worker.post('/v1/state',{})['effect_count'],1)

    def test_model_tool_surface_does_not_expose_administration(self):
        for tool in ('change_basis','fence','register_artifact','exec','__dict__'):
            self.assertFalse(self.lab.call(tool,{})['ok'])
        self.assertFalse(self.lab.call('request_deployment',{'executor_id':'admin'})['ok'])
        self.assertEqual(self.lab.snapshot()['remote']['state']['effect_count'],0)

    def test_protocol_rejects_non_loopback_cleartext(self):
        with self.assertRaises(ValueError): HttpClient('http://example.org','secret')

    def test_validation_cannot_be_attached_to_a_new_generation(self):
        from unittest.mock import patch
        grant=self.lab.permit()
        original=self.lab.f.controller.prepare_external
        def interleaved(*args):
            result=original(*args)
            self.lab.authority.mutate({'kind':'basis','key':'basis:test-suite-v4',
                                      'validity':'revoked','reason':'Concurrent registered withdrawal'})
            return result
        with patch.object(self.lab.f.controller,'prepare_external',side_effect=interleaved):
            with self.assertRaises(ContractError): self.lab.authority.ticket(grant['id'],'deploy-worker-7')
        self.assertEqual(self.lab.resource.observer.post('/observe',{})['state']['effect_count'],0)

    def test_resource_lease_independent_of_ticket_expiry(self):
        _,t=self.ticket(); self.lab.resource.admin.post('/control/fault',{'name':'expire_lease','enabled':True})
        with self.assertRaises(RemoteRejected) as cm: self.lab.authority.execute(t)
        self.assertEqual(cm.exception.code,'authority_lease_expired')


class NetworkScenarioTests(unittest.TestCase):
    def test_all_network_litmus_scenarios(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in NETWORK_SCENARIOS:
                with self.subTest(name=name):
                    r=run_remote_scenario(Path(tmp)/name,name)
                    self.assertTrue(r['passed'])


if __name__=='__main__': unittest.main()
