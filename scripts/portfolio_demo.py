"""Synthetic lifecycle demonstration. No Exchange or Jira connections are created."""
import argparse
import json
from pathlib import Path
import tempfile
import time
from shared_mailbox_mcp.config import Settings
from shared_mailbox_mcp.demo import DemoProvider
from shared_mailbox_mcp.service import MailboxService
from shared_mailbox_mcp.store import Store
from shared_mailbox_mcp.core import MailboxError


def run(pace=0):
    def step(title, value):
        print('\n' + title, flush=True)
        print(json.dumps(value, indent=2), flush=True)
        time.sleep(pace)
    with tempfile.TemporaryDirectory(prefix='portfolio-demo-') as directory:
        settings = Settings.from_env({'MAILBOX_MCP_MODE':'demo', 'MAILBOX_MCP_STATE_DIR':directory})
        store = Store(Path(directory))
        service = MailboxService(settings, store, DemoProvider(store))
        print('M365 MCP | Synthetic access lifecycle | No Microsoft or Jira connection', flush=True)
        initial = service.inspect_access('finance@example.com','jane@example.com')['access']
        step('1. Inspect direct access', {k:initial[k] for k in ('mailbox','user','full_access','send_as')})
        grant = service.plan_access('finance@example.com','jane@example.com',['FullAccess','SendAs'],'Synthetic access request')
        step('2. Prepare a grant plan', {'action':grant['action'],'to_add':grant['to_add'],'status':grant['status']})
        try:
            service.apply_plan(grant['plan_id'])
            raise AssertionError('Approval gate failed')
        except MailboxError:
            step('3. Attempt without approval', {'blocked':True,'remote_changes':False})
        service.approve_plan(grant['plan_id'],'simulated-demo-reviewer')
        applied=service.apply_plan(grant['plan_id'])
        assert applied['status']=='applied'
        step('4. Simulate terminal approval and apply', {'approval':'SIMULATED for this recording',
             'status':applied['status'],'verification':applied['result']['verification'],'added':applied['result']['added']})
        report=service.review_access(['finance@example.com'])
        step('5. Review direct permission entries', {'scope':report['scope'],'entries':report['mailboxes'][0]['entries']})
        remove=service.plan_access('finance@example.com','jane@example.com',['FullAccess','SendAs'],'Synthetic leaver request','remove')
        service.approve_plan(remove['plan_id'],'simulated-demo-reviewer')
        removed=service.apply_plan(remove['plan_id'])
        assert removed['status']=='applied'
        step('6. Plan, simulate approval, remove and verify', {'action':'remove','removed':removed['result']['removed'],
             'verification':removed['result']['verification'], 'full_access':removed['result']['access']['full_access'],
             'send_as':removed['result']['access']['send_as']})
        repeated=service.plan_access('finance@example.com','jane@example.com',['FullAccess','SendAs'],'Repeat check','remove')
        step('7. Repeat request', {'status':repeated['status'], 'note':'No duplicate changes. Group-derived access is outside scope.'})
        print('\nDemo complete. Temporary state discarded. Jira is tested separately with mocked HTTP.',flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--pace',type=float,default=0)
    run(max(0,min(parser.parse_args().pace,5)))
