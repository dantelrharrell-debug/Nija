# Debian container scan findings (2026-12-05)

Source: Trivy SARIF in the `container-scan-*` artifacts of the Artifact Scanning run for `48331526b`
(job IDs 145730995308 Dockerfile, 145730995271 api, 145730995496 dashboard, 145730995613 gateway).
Base `python:3.11-slim-trixie@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535`.

Result rows per image (Trivy counts one row per installed binary package): Dockerfile 48, Dockerfile.api 47, Dockerfile.dashboard 47, Dockerfile.gateway 47.
These are 12 distinct CVEs. Every row has an empty Trivy `Fixed Version`.

## Per-CVE vendor status

Status is quoted from the Debian Security Tracker on 2026-12-05. `no-dsa` means the Debian
Security Team will not issue a security advisory for trixie; a fix may arrive in a point release.
`postponed` means a fix is deferred. Neither means "not affected".

| CVE | Debian source | Binary packages (installed version) | Images | Debian tracker (trixie) | Classification |
|---|---|---|---|---|---|
| [CVE-2025-69720](https://security-tracker.debian.org/tracker/CVE-2025-69720) | ncurses | `libncursesw6` 6.5+20250216-2; `libtinfo6` 6.5+20250216-2; `ncurses-base` 6.5+20250216-2; `ncurses-bin` 6.5+20250216-2 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-119373](https://security-tracker.debian.org/tracker/CVE-2026-119373) | sqlite3 | `libsqlite3-0` 3.46.1-7+deb13u2 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-119374](https://security-tracker.debian.org/tracker/CVE-2026-119374) | sqlite3 | `libsqlite3-0` 3.46.1-7+deb13u2 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-119379](https://security-tracker.debian.org/tracker/CVE-2026-119379) | sqlite3 | `libsqlite3-0` 3.46.1-7+deb13u2 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-16742](https://security-tracker.debian.org/tracker/CVE-2026-16742) | systemd | `libsystemd0` 257.13-1~deb13u1; `libudev1` 257.13-1~deb13u1 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-54369](https://security-tracker.debian.org/tracker/CVE-2026-54369) | acl | `libacl1` 2.3.2-2+b1 | main, api, dashboard, gateway | [trixie] no-dsa (fix first in unstable, then a point release; no individual backport) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-76642](https://security-tracker.debian.org/tracker/CVE-2026-76642) | util-linux | `bsdutils` 1:2.41.5-0+deb13u1; `libblkid1` 2.41.5-0+deb13u1; `liblastlog2-2` 2.41.5-0+deb13u1; `libmount1` 2.41.5-0+deb13u1; `libsmartcols1` 2.41.5-0+deb13u1; `libuuid1` 2.41.5-0+deb13u1; `login` 1:4.16.0-2+really2.41.5-0+deb13u1; `mount` 2.41.5-0+deb13u1; `util-linux` 2.41.5-0+deb13u1 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-78408](https://security-tracker.debian.org/tracker/CVE-2026-78408) | util-linux | `bsdutils` 1:2.41.5-0+deb13u1; `libblkid1` 2.41.5-0+deb13u1; `liblastlog2-2` 2.41.5-0+deb13u1; `libmount1` 2.41.5-0+deb13u1; `libsmartcols1` 2.41.5-0+deb13u1; `libuuid1` 2.41.5-0+deb13u1; `login` 1:4.16.0-2+really2.41.5-0+deb13u1; `mount` 2.41.5-0+deb13u1; `util-linux` 2.41.5-0+deb13u1 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-78409](https://security-tracker.debian.org/tracker/CVE-2026-78409) | util-linux | `bsdutils` 1:2.41.5-0+deb13u1; `libblkid1` 2.41.5-0+deb13u1; `liblastlog2-2` 2.41.5-0+deb13u1; `libmount1` 2.41.5-0+deb13u1; `libsmartcols1` 2.41.5-0+deb13u1; `libuuid1` 2.41.5-0+deb13u1; `login` 1:4.16.0-2+really2.41.5-0+deb13u1; `mount` 2.41.5-0+deb13u1; `util-linux` 2.41.5-0+deb13u1 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-78410](https://security-tracker.debian.org/tracker/CVE-2026-78410) | util-linux | `bsdutils` 1:2.41.5-0+deb13u1; `libblkid1` 2.41.5-0+deb13u1; `liblastlog2-2` 2.41.5-0+deb13u1; `libmount1` 2.41.5-0+deb13u1; `libsmartcols1` 2.41.5-0+deb13u1; `libuuid1` 2.41.5-0+deb13u1; `login` 1:4.16.0-2+really2.41.5-0+deb13u1; `mount` 2.41.5-0+deb13u1; `util-linux` 2.41.5-0+deb13u1 | main, api, dashboard, gateway | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-92925](https://security-tracker.debian.org/tracker/CVE-2026-92925) | redis | `redis-tools` 5:8.0.2-3+deb13u3 | main | [trixie] no-dsa (Minor issue) | Confirmed: the vulnerable version is installed and no trixie fix exists. |
| [CVE-2026-9538](https://security-tracker.debian.org/tracker/CVE-2026-9538) | perl | `perl-base` 5.40.1-6+deb13u1 | main, api, dashboard, gateway | [trixie] postponed (Minor issue; wait for upstream regressions to be sorted out) | Confirmed: the vulnerable version is installed and no trixie fix exists. |

## What this means

- No row is a scanner/vendor discrepancy: Trivy's package and version match the installed
  package, and Debian lists no fixed trixie version for any of the 12 CVEs. `apt-get upgrade` cannot
  clear them.
- No NIJA-specific not-affected argument has been evidenced from the images (for example, that
  `mount`/`login` or the ncurses tools are never run). Any such argument would need image
  evidence and owner approval; none is applied.
- `redis-tools` (CVE-2026-92925) is installed only in the main `Dockerfile`. Removing it would
  change the approved production recipe digest, so it needs owner approval.
- Options: (1) the isolated Alpine path, which clears all 12 but leaves CVE-2026-119586 (see
  `cve-2026-119586-applicability.md`); (2) wait for Debian point releases; (3) an owner-approved,
  evidenced exception per CVE. None is applied; the four required Docker scans stay red.
