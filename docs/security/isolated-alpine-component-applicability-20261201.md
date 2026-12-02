# Isolated Alpine component applicability — 2026-12-01

This note records component evidence for an isolated candidate. It does not apply a scanner exception,
declare the complete image unaffected, authorize deployment, or approve production trading.
The raw Trivy and Grype high findings remain release blockers pending exact-image review.

## Evidence identity and observed results

The reviewed [candidate run][run] built PR head
`68e4c6b8598874fe17fb06b86e2c8995bf2e477b` at checkout
`bb82b8bb7760208eff780412c2a8d2ce476a35cc`.
The [uploaded artifact][artifact] is `isolated-alpine-runtime-bb82b8bb7760208eff780412c2a8d2ce476a35cc`,
36,244,284 bytes, with SHA256
`6bb6187f888346fabbc5611b5a7652fbac1b1939d72d0577a0cfdd6b707bb3ce`.
All 98 entries in its retained `SHA256SUMS.txt` were verified.

`scan-target.json` binds these digests to that checkout; build metadata confirms both digests,
and the Trivy image metadata and Grype result locations independently agree on the image config:

- Image config: `sha256:c9049ced58968b939c48d4310fe6d04e479b83fb6b3533599518ffa7a74834a1`.
- Build manifest: `sha256:688fb72d0eab5a7518bbfd57d36cb4f3286f0448ef6a8ac4bb3c549335467820`.

The complete dependency build, native-runtime probe and both startup boundaries passed.
Trivy 0.70.0 retained one HIGH finding, CVE-2025-47273 for an SBOM-derived setuptools 70.3.0 component.
Grype 0.110.0 retained one HIGH finding, CVE-2026-119586 for sqlite-libs 3.54.1-r100,
plus 26 medium and five low findings. Both vulnerability gates failed.

The dependency-tree cleanup removed the old pip 24.0, setuptools 79.0.1, jaraco.context 5.3.0 and wheel
0.45.1 metadata. Compared with [run 46821465032][prior-run], ten Grype Python findings disappeared and
no new Grype rule appeared. This is evidence of that cleanup, not clearance of the remaining findings.

## SQLite: library component versus retained shell archive

[SQLite's advisory analysis][sqlite-cves] assigns CVE-2026-119586 to the command-line shell's `.recover`
behavior and explicitly distinguishes it from the core library. The [NVD record][sqlite-nvd] describes
the shell issue through 3.54.1. The retained Grype finding uses a CPE match for sqlite-libs; its report
provides no fixed version. Neither the experimental r100 revision nor this note proves remediation.

The artifact's `nija-sqlite-backport/packages/nija-experimental/x86_64/sqlite-libs-3.54.1-r100.apk` has SHA256
`c1fa1f688fed9fa11cdebf5687b7ca7edded6a92b177f6911ec1631b9869d01b`.
Inspection of its complete non-metadata file payload found only:

- `usr/lib/libsqlite3.so.3.54.1`, a regular library file with SHA256
  `2a0a9f55c43f4f1d1f6021a951ca02653690264352e7a0ff4d80fbe85da3ecca`.
- `usr/lib/libsqlite3.so.0`, a symlink whose exact relative target is `libsqlite3.so.3.54.1`.

The successful native probe records the same installed library hash, source identity and APK version.
Retained `package-verification.json`, APK installation evidence and signature-verification log bind
the package to the candidate build's public key. That signer identifies this CI build; it is neither
an Alpine vendor signature nor independent approval. Local inspection did not execute package contents.

These facts support a library-only applicability assessment for the identified sqlite-libs component.
They do not support the withdrawn claim that the complete image lacks shell bytes: the candidate recipe
copies the full backport evidence directory under `/opt/nija-sqlite-backport`, including
`sqlite-3.54.1-r100.apk`. That separate archive contains `usr/bin/sqlite3`.
An installed-PATH absence check cannot establish absence of that archived executable.

The corrected package guard accepts the authenticated library path and exact symlink target, rejecting
other file payload, duplicate paths, redirected links and missing members. Synthetic tests exercise
those rejections; both retained 977b3e1 and 68e4c6b APKs also pass the corrected inspection with their
recorded hashes unchanged. These checks do not replace APK signature verification or the native probe.

## pip's embedded setuptools inventory

The retained Trivy report distinguishes installed setuptools 84.1.0 from setuptools 70.3.0 discovered
by its SBOM analyzer. Current jaraco.context 6.1.0 and wheel 0.46.3 metadata remain; their old high
findings are absent. Changing the top-level setuptools pin does not change pip's embedded SBOM.

The native probe and pip acquisition report bind pip 26.3 to the [official wheel][pip-wheel], SHA256
`f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13`.
Inspection of that hash-verified upstream archive found `pip/_vendor/bom.cdx.json` with SHA256
`5c78ac0296d2e95805bdad6b8dfbdaa292eab2506bf0e519f4a4c1a6fc4310e8`.
Its setuptools 70.3.0 entry and other versioned components agree with the SBOM-derived Trivy inventory.

The wheel contains the vendored `pkg_resources` module and licenses, with no `setuptools/` module tree
or `package_index.py`. pip's [vendoring policy][pip-vendoring] describes this deliberately reduced
subset. The [setuptools advisory][setuptools-advisory] concerns `PackageIndex` download handling and
lists 78.1.1 as the fixed full-package release. The subset evidence supports further applicability
review; it is not direct proof of every file in the final candidate filesystem. The unfiltered report
and original embedded SBOM remain intact. No metadata was deleted to change scanner attribution.

## Why the machine-applied VEX was withdrawn

Commit `1112728f10a2b53be2d3cdd9f85f9204f7f459af` introduced a static VEX with an unsupported whole-image
shell-absence claim, no binding to the built image digest and no prerequisite requiring successful
payload/native evidence before applying it. Its string document version also violated the OpenVEX
0.2 [integer version field][vex-schema], as used by Grype's [pinned parser dependency][vex-parser].

The workflow now retains normal SARIF validation and copies the actual scanner report without a
CVE-absence assertion or VEX input. Any later applicability exception requires review of the exact
image and component identity, truthful treatment of retained archives, successful authenticated
payload/runtime evidence, verified scanner matching, and preservation of the original unfiltered
results. This note is supporting evidence for that review, not an applied exception or release gate pass.

[run]: https://github.com/dantelrharrell-debug/Nija/actions/runs/46824442989
[artifact]: https://github.com/dantelrharrell-debug/Nija/actions/runs/46824442989/artifacts/15578032576
[prior-run]: https://github.com/dantelrharrell-debug/Nija/actions/runs/46821465032
[sqlite-cves]: https://sqlite.org/cves.html
[sqlite-nvd]: https://nvd.nist.gov/vuln/detail/CVE-2026-119586
[pip-wheel]: https://files.pythonhosted.org/packages/07/25/ee8c38ae72d66b844ce8eb9711ba905dba21ca1a8a0c960057c41cd23337/pip-26.3-py3-none-any.whl
[pip-vendoring]: https://github.com/pypa/pip/blob/26.3/src/pip/_vendor/README.rst
[setuptools-advisory]: https://github.com/pypa/setuptools/security/advisories/GHSA-5rjg-fvgr-3xxf
[vex-schema]: https://github.com/openvex/spec/blob/main/openvex_json_schema.json
[vex-parser]: https://github.com/openvex/go-vex/blob/v0.2.7/pkg/vex/vex.go#L90
