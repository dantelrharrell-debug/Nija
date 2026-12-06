# rfc3986-validator 0.1.1 investigation (2026-12-05)

- Pinned in `requirements-notebooks.txt` only, as a hard dependency of `jupyter-events==0.12.0`.
  `jupyter-events` 0.12.1 (latest on PyPI today) still requires `rfc3986-validator>=0.1.1`, so no upgrade removes it.
- PyPI: 0.1.1 is the only release (2019-10-28). Files and PyPI SHA-256:
  `rfc3986_validator-0.1.1-py2.py3-none-any.whl` `2f235c432ef459970b4306369336b9d5dbdda31b510ca1e327636e01f528bfa9`,
  `rfc3986_validator-0.1.1.tar.gz` `3d44bde7921b3b9ec3ae4e3adca370438eccebc676456449b145d533b240d055`.
  `requirements-notebooks.txt` pins the version only, not these hashes. No PEP 740 attestation exists.
- GuardDog `potentially_compromised_email_domain`: the maintainer address domain was re-registered after the
  release. This is an account-takeover risk for a *future* upload, not evidence that 0.1.1 is altered. PyPI does not
  allow re-uploading an existing filename, but a new version could be published by whoever controls the domain.
- Not used by any production Dockerfile. It is only scanned by `security-scan.yml` and `artifact-scanning.yml`.

## Options (owner decision; none applied)

1. Remove the Jupyter stack from `requirements-notebooks.txt` (if notebooks are not needed) — clears the finding.
2. Add `--hash` pins for the two files above and accept the finding for the notebooks scan only (requires your explicit approval).
3. Vendor a reviewed copy (a single ~50-line regex module) under a new name. That needs a fork of `jupyter-events`
   metadata, so it is not recommended.

The finding stays unresolved; it is not waived.
