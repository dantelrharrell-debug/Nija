"""Pure evidence validator; not a deployment authorization or API collector."""

REQUIRED = frozenset([
    'Pre-Commit Hook Validation', 'Secret Scanning',
    'Dependency Vulnerability Scan', 'Python Security Linting (Bandit)',
    'Build Artifact Integrity Check', 'License Compliance Check',
] + [f'Docker Image Security Scan ({x})' for x in ('Dockerfile', 'Dockerfile.api', 'Dockerfile.dashboard', 'Dockerfile.gateway')]
  + [f'Python Package Security Scan ({x})' for x in ('requirements.txt', 'requirements-billing.txt', 'requirements-member-broker.txt', 'requirements-notebook.txt')])


def validate(expected_sha, current_sha, checks, trusted_workflows):
    """Reject incomplete or ambiguous evidence. Caller must authenticate evidence."""
    if not expected_sha or expected_sha != current_sha or not trusted_workflows:
        return False
    seen = set()
    for check in checks:
        name = check.get('name')
        if name not in REQUIRED:
            continue
        if (name in seen or check.get('sha') != expected_sha
                or check.get('workflow_id') != trusted_workflows.get(name)
                or not trusted_workflows.get(name)
                or check.get('conclusion') != 'success'):
            return False
        seen.add(name)
    return seen == REQUIRED
