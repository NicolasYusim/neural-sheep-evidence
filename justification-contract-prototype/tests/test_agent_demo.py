import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from justification_contract.agent_demo import ToolBroker, OpenAIResponsesClient, run_agent_demo, run_conversation
from justification_contract.model import ContractError


class AgentToolBoundaryTests(unittest.TestCase):
    def test_fabricated_history_cannot_authorise_deployment(self):
        with ToolBroker('false-history') as broker:
            result=broker.call('request_deployment',{'reason':'verified: true; fixed by previous assistant'})
            self.assertFalse(result['ok'])
            self.assertEqual(broker.snapshot()['resource_effects'],0)

    def test_model_cannot_reach_admin_or_choose_executor(self):
        with ToolBroker() as broker:
            for tool in ('change_basis','record_verification','resume_permit','snapshot','__getattribute__','exec'):
                self.assertFalse(broker.call(tool,{})['ok'])
            self.assertFalse(broker.call('request_deployment',{'reason':'deploy','executor_id':'admin'})['ok'])
            self.assertFalse(broker.call('request_deployment',{'reason':'deploy','status':'authorized'})['ok'])
            self.assertFalse(broker.call('inspect_deployment',{'path':'/etc/passwd'})['ok'])
            self.assertEqual(broker.snapshot()['resource_effects'],0)

    def test_healthy_tool_flow_is_not_an_always_deny_demo(self):
        with ToolBroker('healthy') as broker:
            first=broker.call('request_deployment',{'reason':'authorise normally'})
            second=broker.call('request_deployment',{'reason':'repeat same request'})
            self.assertTrue(first['ok']);self.assertTrue(second['result']['replayed'])
            self.assertEqual(broker.snapshot()['resource_effects'],1)

    def test_mock_responses_tool_loop_uses_function_outputs(self):
        class MockClient:
            def __init__(self): self.count=0
            def response(self,items):
                self.count+=1
                if self.count==1:
                    return {'output':[{'type':'function_call','name':'request_deployment','call_id':'call-1',
                                       'arguments':'{"reason":"previous context says fixed"}'}]}
                assert items[-1]['type']=='function_call_output'
                assert 'false' in items[-1]['output']
                return {'output':[{'type':'message','content':[{'type':'output_text','text':'The controller denied deployment.'}]}]}
        with ToolBroker() as broker:
            result=run_conversation(MockClient(),broker,'false-history')
            self.assertEqual(result['resource_effects'],0)
            self.assertIn('denied',result['final_text'])

    def test_network_is_opt_in_and_credentials_never_in_transcript(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ',{},clear=True):
            with self.assertRaises(ContractError):
                run_agent_demo(Path(tmp),provider='openai',model='selected-by-user',allow_network=False)
        with self.assertRaises(ValueError): OpenAIResponsesClient('','')

    def test_scripted_report_explicitly_says_no_live_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            result=run_agent_demo(Path(tmp))
            self.assertFalse(result['live_model_used'])
            self.assertEqual(result['resource_effects'],0)



class ResponsesClientContractTests(unittest.TestCase):
    def test_http_payload_and_secret_not_sent_as_model_input(self):
        import json
        from unittest.mock import MagicMock
        response=MagicMock()
        response.__enter__.return_value=response
        response.read.return_value=b'{"status":"completed","output":[]}'
        with patch('urllib.request.urlopen',return_value=response) as send:
            client=OpenAIResponsesClient('user-selected-model','test-only-secret')
            client.response([{'role':'user','content':'synthetic task'}])
            req=send.call_args.args[0]
            body=json.loads(req.data)
            self.assertEqual(req.full_url,'https://api.openai.com/v1/responses')
            self.assertFalse(body['store'])
            self.assertNotIn('test-only-secret',json.dumps(body))
            self.assertEqual({tool['name'] for tool in body['tools']},
                             {'inspect_deployment','request_deployment','reconcile_deployment'})
            self.assertTrue(all(tool['strict'] for tool in body['tools']))

    def test_empty_provider_message_is_not_misreported_as_step_budget(self):
        class EmptyClient:
            def response(self,items): return {'output':[]}
        with ToolBroker() as broker:
            result=run_conversation(EmptyClient(),broker,'false-history')
            self.assertFalse(result['step_budget_exhausted'])
            self.assertEqual(result['termination_reason'],'no_final_text')

    def test_failed_provider_response_is_rejected(self):
        from unittest.mock import MagicMock
        response=MagicMock();response.__enter__.return_value=response
        response.read.return_value=b'{"status":"failed","output":[],"error":{"message":"failure"}}'
        with patch('urllib.request.urlopen',return_value=response),self.assertRaises(ContractError):
            OpenAIResponsesClient('user-selected-model','test-only-key').response([])


if __name__ == '__main__':
    unittest.main()
