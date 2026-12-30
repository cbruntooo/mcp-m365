from __future__ import annotations
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from shared_mailbox_mcp.config import Settings
from shared_mailbox_mcp.core import MailboxError
from shared_mailbox_mcp.demo import DemoProvider
from shared_mailbox_mcp.service import MailboxService
from shared_mailbox_mcp.store import Store
from shared_mailbox_mcp.jira import JiraClient, NoRedirect
from shared_mailbox_mcp.reports import csv_report


class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        settings = Settings.from_env({'MAILBOX_MCP_STATE_DIR': self.tmp.name})
        self.store = Store(Path(self.tmp.name))
        self.service = MailboxService(settings, self.store, DemoProvider(self.store))

    def removal(self, permissions=None):
        return self.service.plan_access('finance@example.com', 'alex@example.com',
            permissions or ['FullAccess', 'SendAs'], 'Synthetic leaver', 'remove')

    def approve_apply(self, plan):
        self.service.approve_plan(plan['plan_id'], 'test-reviewer')
        return self.service.apply_plan(plan['plan_id'])

    def test_remove_only_present_rights_and_replay(self):
        plan = self.removal()
        self.assertEqual(plan['to_remove'], ['FullAccess'])
        self.assertEqual(plan['already_absent'], ['SendAs'])
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan['plan_id'])
        result = self.approve_apply(plan)
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(result['result']['removed'], ['FullAccess'])
        self.assertFalse(result['result']['access']['full_access'])
        self.assertTrue(self.service.apply_plan(plan['plan_id'])['idempotent_replay'])
        self.assertEqual(self.removal()['status'], 'no_change')

    def test_removing_one_right_preserves_the_other(self):
        grant = self.service.plan_access('finance@example.com', 'alex@example.com', ['SendAs'], 'Test')
        self.approve_apply(grant)
        result = self.approve_apply(self.removal(['FullAccess']))
        self.assertFalse(result['result']['access']['full_access'])
        self.assertTrue(result['result']['access']['send_as'])

    def test_removal_stale_and_write_disabled(self):
        plan = self.removal()
        self.service.approve_plan(plan['plan_id'], 'test')
        self.service.settings = replace(self.service.settings, enable_writes=False)
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan['plan_id'])
        self.service.settings = replace(self.service.settings, enable_writes=True)
        with self.store.connection() as con:
            con.execute('UPDATE demo_permissions SET send_as=1')
        self.assertEqual(self.service.apply_plan(plan['plan_id'])['status'], 'stale')

    def test_expired_removal_does_not_apply(self):
        plan = self.removal()
        self.service.approve_plan(plan['plan_id'], 'test')
        self.service.clock = lambda: 9999999999
        with self.assertRaisesRegex(MailboxError, 'expired'):
            self.service.apply_plan(plan['plan_id'])

    def test_partial_removal_requires_review_and_no_retry(self):
        self.approve_apply(self.service.plan_access('finance@example.com', 'alex@example.com', ['SendAs'], 'Test'))
        real = self.service.provider
        def partial(mailbox, user, permissions, expected):
            result = real.remove(mailbox, user, ['FullAccess'], expected)
            result['errors'] = {'SendAs': 'private-secret'}
            return result
        self.service.provider = Mock(wraps=real)
        self.service.provider.remove.side_effect = partial
        result = self.approve_apply(self.removal())
        self.assertEqual(result['status'], 'needs_review')
        self.assertNotIn('private-secret', str(result))
        with self.assertRaises(MailboxError):
            self.service.apply_plan(result['plan_id'])
        self.assertEqual(self.service.provider.remove.call_count, 1)

    def test_unknown_removal_result_never_retries(self):
        self.service.provider = Mock(wraps=self.service.provider)
        self.service.provider.remove.side_effect = TimeoutError('sensitive')
        result = self.approve_apply(self.removal())
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['result']['verification'], 'unknown')
        self.assertNotIn('sensitive', str(result))

    def test_report_has_real_entries_and_empty_mailbox(self):
        report = self.service.review_access(['finance@example.com', 'support@example.com'])
        self.assertTrue(report['complete'])
        self.assertEqual(report['mailboxes'][0]['entries'][0]['trustee'], 'alex@example.com')
        self.assertEqual(report['mailboxes'][1]['entries'], [])
        self.assertIn('No direct entries', csv_report(report))
        self.assertIn('direct_entries_only', csv_report(report))

    def test_report_validates_all_scope_before_first_lookup(self):
        self.service.provider = Mock(wraps=self.service.provider)
        for selected in ([], ['finance@example.com', 'payroll@example.com'], ['finance@example.com']*21):
            with self.assertRaises(MailboxError):
                self.service.review_access(selected)
        self.service.provider.review.assert_not_called()

    def test_report_provider_error_or_wrong_identity_never_returns_empty_success(self):
        self.service.provider = Mock()
        self.service.provider.review.side_effect = RuntimeError('private-secret')
        with self.assertRaises(MailboxError) as error:
            self.service.review_access(['finance@example.com'])
        self.assertNotIn('private-secret', str(error.exception))
        self.service.provider.review.side_effect = None
        self.service.provider.review.return_value = {'mailbox':'other@example.com','entries':[]}
        with self.assertRaises(MailboxError):
            self.service.review_access(['finance@example.com'])

    def test_csv_protects_formula_trustees(self):
        report = self.service.review_access(['finance@example.com'])
        report['mailboxes'][0]['entries'][0]['trustee'] = '  =HYPERLINK("x")'
        self.assertIn("'  =HYPERLINK", csv_report(report))

    def test_invalid_action_and_jira_without_configuration(self):
        for kwargs in ({'action':'arbitrary'}, {'ticket':'IT-123'}):
            with self.assertRaises(MailboxError):
                self.service.plan_access('finance@example.com','alex@example.com',['FullAccess'],'Test',**kwargs)

    def linked(self):
        client = Mock()
        client.enable_comments = True
        client.resolve.return_value = {'key':'IT-123','id':'123','base_url':'https://example.atlassian.net'}
        client.publish.return_value = '987'
        self.service.jira = client
        plan = self.service.plan_access('finance@example.com','alex@example.com',['FullAccess'],'Test','remove','IT-123')
        return client, plan

    def test_jira_link_is_stored_and_never_approves(self):
        client, plan = self.linked()
        self.assertEqual(plan['status'], 'pending')
        self.assertEqual(self.service.get_plan(plan['plan_id'])['jira']['key'],'IT-123')
        with self.assertRaises(MailboxError):
            self.service.sync_jira(plan['plan_id'])
        client.publish.assert_not_called()
        self.assertEqual(self.store.audit_events()[0]['details']['jira']['key'],'IT-123')

    def test_jira_sync_is_explicit_and_idempotent(self):
        client, plan = self.linked()
        self.approve_apply(plan)
        client.publish.assert_not_called()
        self.assertEqual(self.service.sync_jira(plan['plan_id'])['status'],'sent')
        self.service.sync_jira(plan['plan_id'])
        client.publish.assert_called_once()

    def test_unknown_jira_delivery_is_not_retried(self):
        client, plan = self.linked()
        self.approve_apply(plan)
        client.publish.side_effect = TimeoutError('private-secret')
        result = self.service.sync_jira(plan['plan_id'])
        self.assertEqual(result['status'],'needs_review')
        self.assertNotIn('private-secret', str(result))
        with self.assertRaises(MailboxError):
            self.service.sync_jira(plan['plan_id'])
        self.assertEqual(self.service.get_plan(plan['plan_id'])['status'],'applied')
        client.publish.assert_called_once()

    def test_disabled_comments_do_not_claim_publication(self):
        client, plan = self.linked()
        self.approve_apply(plan)
        client.enable_comments = False
        with self.assertRaises(MailboxError):
            self.service.sync_jira(plan['plan_id'])
        self.assertNotIn('jira_sync',self.service.get_plan(plan['plan_id']))


class JiraTests(unittest.TestCase):
    def client(self, **kwargs):
        return JiraClient('https://example.atlassian.net', 'test@example.com', 'fake-token', 'IT', **kwargs)

    def test_rejects_wrong_sites_and_projects(self):
        for url in ['http://example.atlassian.net','https://evil.example','https://user@example.atlassian.net',
                    'https://example.atlassian.net/path','https://example.atlassian.net?x=1']:
            with self.assertRaises(MailboxError):
                JiraClient(url,'user','token','IT')
        client=self.client()
        for key in ['OTHER-1','IT-1/../../x','it-1','IT-0']:
            with self.assertRaises(MailboxError): client.key(key)

    def test_redirect_is_rejected(self):
        with self.assertRaises(MailboxError):
            NoRedirect().redirect_request(None,None,302,'',{},'https://evil.example')

    @patch('shared_mailbox_mcp.jira.urllib.request.build_opener')
    def test_request_has_timeout_and_sanitised_errors(self, build):
        build.return_value.open.side_effect = RuntimeError('fake-token private')
        with self.assertRaises(MailboxError) as error:
            self.client().resolve('IT-1')
        self.assertNotIn('fake-token',str(error.exception))
        self.assertEqual(build.return_value.open.call_args.kwargs['timeout'],20)
        self.assertEqual(build.return_value.open.call_count,1)

    @patch('shared_mailbox_mcp.jira.urllib.request.build_opener')
    def test_get_uses_fixed_site_and_validates_response(self, build):
        response=build.return_value.open.return_value.__enter__.return_value
        response.status=200
        response.read.return_value=b'{"key":"IT-1","id":"111"}'
        self.assertEqual(self.client().resolve('IT-1')['id'],'111')
        request=build.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://example.atlassian.net/rest/api/3/issue/IT-1?fields=status')
        response.read.return_value=b'{"key":"IT-2","id":"111"}'
        with self.assertRaises(MailboxError): self.client().resolve('IT-1')

    def test_comment_uses_adf_and_immutable_issue_id_without_sensitive_text(self):
        client=self.client(enable_comments=True)
        link={'key':'IT-1','id':'111','base_url':client.base_url}
        client._request=Mock(side_effect=[{'key':'IT-1','id':'111'},{'id':'222'}])
        result=client.publish({'jira':link,'plan_id':'a'*32,'action':'remove','permissions':['FullAccess'],
            'completed_at':'2026-12-30T12:00:00Z','reason':'private request','mailbox':'private@example.com'})
        self.assertEqual(result,'222')
        args=client._request.call_args.args
        self.assertEqual(args[0],'issue/111/comment')
        self.assertEqual(args[1]['body']['type'],'doc')
        self.assertNotIn('private',str(args[1]))

    def test_changed_site_or_issue_prevents_post(self):
        client=self.client(enable_comments=True)
        client._request=Mock(return_value={'key':'IT-1','id':'999'})
        with self.assertRaises(MailboxError):
            client.check_link({'key':'IT-1','id':'111','base_url':client.base_url})
        with self.assertRaises(MailboxError):
            client.check_link({'key':'IT-1','id':'111','base_url':'https://other.atlassian.net'})
        self.assertEqual(client._request.call_count,1)

if __name__ == '__main__': unittest.main()
