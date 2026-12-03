"""Read-only GitHub evidence collection for the isolated Pages gate."""
import json
import os
import re
from urllib.parse import urlencode
from http.client import HTTPSConnection

from scripts.verify_pages_release import REQUIRED, validate

REPO = 'dantelrharrell-debug/Nija'
WORKFLOWS = (228045008, 228490182)


def collect(sha, token):
    if not re.fullmatch(r'[0-9a-f]{40}', sha) or not token:
        raise ValueError('Missing authenticated commit identity')

    def get(path, params=None):
        url = f'/repos/{REPO}/{path}'
        if params:
            url += '?' + urlencode(params)
        connection = HTTPSConnection('api.github.com', timeout=20)
        try:
            connection.request('GET', url, headers={'Authorization': 'Bearer ' + token,
                'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})
            response = connection.getresponse()
            if response.status != 200:
                raise OSError('GitHub evidence request failed')
            return json.load(response)
        finally:
            connection.close()

    def current():
        return get('branches/main')['commit']['sha']

    if current() != sha:
        return False
    checks = []
    trusted = {}
    for workflow in WORKFLOWS:
        result = get(f'actions/workflows/{workflow}/runs', {'head_sha': sha, 'event': 'push', 'per_page': 100})
        runs = result['workflow_runs']
        if result['total_count'] != 1 or len(runs) != 1:
            return False
        run = runs[0]
        if (run['head_sha'] != sha or run['head_branch'] != 'main' or run['event'] != 'push'
                or run['workflow_id'] != workflow or run['status'] != 'completed'
                or run['conclusion'] != 'success' or run['head_repository']['full_name'] != REPO):
            return False
        result = get(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", {'per_page': 100})
        if result['total_count'] != len(result['jobs']):
            return False
        for job in result['jobs']:
            name = job['name']
            if name not in REQUIRED:
                continue
            expected = WORKFLOWS[1] if name.startswith(('Docker Image', 'Python Package', 'Build Artifact', 'License Compliance')) else WORKFLOWS[0]
            if workflow != expected or job['status'] != 'completed':
                return False
            trusted[name] = expected
            checks.append(dict(name=name, sha=run['head_sha'], workflow_id=workflow, conclusion=job['conclusion']))
    return validate(sha, current(), checks, trusted)


if __name__ == '__main__':
    raise SystemExit(0 if collect(os.environ['EXPECTED_SHA'], os.environ['GITHUB_TOKEN']) else 1)
