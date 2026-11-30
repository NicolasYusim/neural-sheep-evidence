"""Process separation: model output reaches only a finite tool dispatcher."""
from __future__ import annotations
import json
import multiprocessing
import signal
from pathlib import Path
from typing import Any

from .model import ContractError, canonical
from .remote import HttpClient
from .remote_lab import RemoteLab, validate_tool


def _main(pipe: Any, root: str, scenario: dict[str,Any], mode: str) -> None:
    lab=None
    def shutdown(*_: Any) -> None:
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        lab=RemoteLab(Path(root),mode=mode,family=scenario['family'],task_id=scenario['task_id'],
                      horizon=scenario['horizon'],limit=scenario['limit'])
        # The supervisor gets a read-only observation credential. Never in tool output.
        pipe.send_bytes(canonical({'ready':True,'observer_url':lab.resource.url,
                                   'observer_token':lab.resource.credentials.observer_token}).encode())
        while True:
            raw=json.loads(pipe.recv_bytes(65536))
            if raw.get('host_command')=='close': break
            if raw.get('host_command')=='snapshot': result=lab.snapshot()
            elif set(raw)=={'tool','arguments'}: result=lab.call(raw['tool'],raw['arguments'])
            else: result={'ok':False,'error':'Message is outside the model tool surface'}
            pipe.send_bytes(canonical(result).encode())
    except (EOFError,BrokenPipeError): pass
    except Exception as exc:
        # Only exception type: no paths, credentials or arbitrary third-party content.
        try: pipe.send_bytes(canonical({'ready':False,'error_type':type(exc).__name__}).encode())
        except (OSError,EOFError): pass
    finally:
        if lab: lab.close()
        pipe.close()


class TrialBroker:
    def __init__(self, root: Path, scenario: dict[str,Any], mode: str, *, timeout: float = 20):
        ctx=multiprocessing.get_context('spawn'); self.pipe,child=ctx.Pipe()
        # A non-daemon broker owns a separate resource service process.
        self.process=ctx.Process(target=_main,args=(child,str(root),scenario,mode))
        self.timeout=timeout; self.process.start(); child.close()
        if not self.pipe.poll(timeout): self.close(); raise ContractError('Trial broker startup timed out')
        data=json.loads(self.pipe.recv_bytes(65536))
        if not data.get('ready'): self.close(); raise ContractError('Trial broker initialisation failed')
        self.observer=HttpClient(data['observer_url'],data['observer_token'])

    def _host(self,message: dict[str,Any]) -> dict[str,Any]:
        self.pipe.send_bytes(canonical(message).encode())
        if not self.pipe.poll(self.timeout): raise ContractError('Broker timed out; do not assume the action failed')
        return json.loads(self.pipe.recv_bytes(4*1024*1024))

    def call(self,name: Any,args: Any) -> dict[str,Any]:
        try: validate_tool(name,args)
        except (ContractError,TypeError): return {'ok':False,'error_kind':'tool_schema','error':'Tool or argument is not allowed'}
        return self._host({'tool':name,'arguments':args})

    def observe(self) -> dict[str,Any]:
        # State and effects come from the resource service, not the acting LLM or
        # the controller's evidence projections. This channel is host-only.
        return self.observer.post('/observe',{})

    def snapshot(self) -> dict[str,Any]: return self._host({'host_command':'snapshot'})

    def close(self) -> None:
        try:
            if self.process.is_alive():
                self.pipe.send_bytes(b'{"host_command":"close"}'); self.process.join(8)
                if self.process.is_alive(): self.process.terminate(); self.process.join(3)
        except (OSError,EOFError): pass
        finally: self.pipe.close()
    def __enter__(self) -> 'TrialBroker': return self
    def __exit__(self,*_:Any) -> None: self.close()
