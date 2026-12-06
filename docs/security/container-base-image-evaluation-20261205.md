# Base-image evaluation for the four Docker scans (2026-12-05)

Local, unauthenticated pulls on 2026-12-05; scanned with Grype (local DB) against the bare base image,
before NIJA's own `apt-get upgrade`/`apk upgrade` layers. Nothing here changes a Dockerfile or a gate.

| Image | Digest | HIGH+CRITICAL | with a fixed version | without a fix |
|---|---|---|---|---|
| python:3.11-slim-trixie (current family) | `sha256:7032841967d0…` | 84 | 29 | 55 |
| python:3.11-slim-bookworm | `sha256:ef56ae98435c…` | 88 | 7 | 81 |
| python:3.11-alpine (Alpine 3.24.4) | `sha256:7fbad8e4652e…` | 37 | 33 | 4 |
| gcr.io/distroless/python3-debian12:nonroot | `sha256:7d1042ce588a…` | 125 | 58 | 67 |
| cgr.dev/chainguard/python:latest-dev (Wolfi) | `sha256:b00f13b4fa2a…` | 0 | 0 | 0 |

Full digests: trixie `python@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34`, bookworm `python@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1`, alpine `python@sha256:7fbad8e4652eae0186429a6f26cf5b23e27e8c6fd7ac4d0cfd7a6988cdeea1e1`,
distroless `gcr.io/distroless/python3-debian12@sha256:7d1042ce588ab97019fe95c24ffca7bc5a82ccdac572511d5e09bda4435c89c5`, chainguard `cgr.dev/chainguard/python@sha256:b00f13b4fa2adacf63ae845c9189b0d124577fb3e00fc90cbe0190bb6bd9f5c3`.

## Findings

- **Debian (trixie, bookworm, distroless-debian12):** every Debian option keeps dozens of HIGH findings with
  no fixed version. Bookworm and distroless are worse than trixie. The CI images already upgrade packages, so
  the remaining 47-48 HIGH rows are the no-fix set; switching Debian release does not clear them.
- **Alpine 3.24 (`python:3.11-alpine`):** most HIGH rows have fixes and are cleared by `apk upgrade`; the
  existing isolated Alpine candidate shows exactly one remaining HIGH (CVE-2026-119586, sqlite-libs).
  This is the only supported Python 3.11 path that gets close to zero.
- **Chainguard/Wolfi:** zero HIGH/CRITICAL, but the free `latest-dev` tag ships Python 3.15.2. Python 3.11
  is pinned (`runtime.txt`), and versioned Chainguard tags require a paid subscription, so it is excluded
  (no additional purchases authorized).

## Recommendation (owner decision)

Promote the isolated Alpine candidate for the four images once the CVE-2026-119586 decision is made, after
the full Alpine compatibility suite passes for each image. Keep Debian scans failing until then; no waiver.
