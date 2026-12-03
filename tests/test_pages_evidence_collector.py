import io
import json
import unittest
from unittest.mock import patch
from scripts.collect_pages_evidence import collect, WORKFLOWS, REPO
from scripts.verify_pages_release import REQUIRED

SHA = 'a' * 40

class CollectorTests(unittest.TestCase):
    def response(self, method, url, headers):
        self.assertEqual(method, 'GET')
        self.assertEqual(headers['Authorization'], 'Bearer synthetic')
        if '/branches/main' in url:
            data = {'commit': {'sha': SHA}}
        elif '/workflows/' in url:
            workflow = next(w for w in WORKFLOWS if f'/workflows/{w}/' in url)
            data = {'total_count': 1, 'workflow_runs': [dict(id=workflow, workflow_id=workflow, head_sha=SHA, head_branch='main', event='push', status='completed', conclusion='success', head_repository={'full_name': REPO}, run_attempt=1)]}
        else:
            workflow = next(w for w in WORKFLOWS if f'/runs/{w}/' in url)
            jobs = [dict(name=n, status='completed', conclusion='success') for n in REQUIRED if (n.startswith(('Docker Image', 'Python Package', 'Build Artifact', 'License Compliance'))) == (workflow == WORKFLOWS[1])]
            data = {'total_count': len(jobs), 'jobs': jobs}
        response = io.BytesIO(json.dumps(data).encode())
        response.status = 200
        self.connection.getresponse.return_value = response

    @patch('scripts.collect_pages_evidence.HTTPSConnection')
    def test_complete(self, api):
        self.connection = api.return_value
        self.connection.request.side_effect = self.response
        self.assertTrue(collect(SHA, 'synthetic'))

    @patch('scripts.collect_pages_evidence.HTTPSConnection')
    def test_wrong_main(self, api):
        response = io.BytesIO(b'{"commit":{"sha":"wrong"}}')
        response.status = 200
        api.return_value.getresponse.return_value = response
        self.assertFalse(collect(SHA, 'synthetic'))

    def test_missing_token(self):
        with self.assertRaises(ValueError):
            collect(SHA, '')

    @patch('scripts.collect_pages_evidence.HTTPSConnection', side_effect=OSError('unavailable'))
    def test_api_failure(self, api):
        with self.assertRaises(OSError):
            collect(SHA, 'synthetic')
