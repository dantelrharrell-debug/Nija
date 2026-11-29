# Foundations private Google Drive rehearsal

This opt-in adapter is for the existing Foundations TEST service only. It has no
effect on production, checkout, or other media origins. Neither Drive permissions
nor IONOS files should be changed from this rehearsal.

1. Keep the originals owner-only and use only a dedicated Google service identity
   with Viewer access to the approved rehearsal files. Do not reuse an owner's
   personal OAuth grant, make a public link, or grant Drive-wide access to unrelated
   files. Use an approved credential stored only as a Render Secret File, never in
   this repository, logs, or chat.
2. Do not grant Editor or try to read revision history with a Viewer. Test the
   dedicated identity on a disposable synthetic MP4 before sharing any course
   files. The identity must be able to read the file metadata, including
   `headRevisionId`, and download the current blob. Keep the file IDs and
   approved revision IDs pinned. The adapter denies replacements rather than
   serving an old revision; Keep Forever is not required by this adapter.
3. After authorized dependency review, install the read-only SDK only in this
   sandbox. The separate CPython 3.11 Linux x86_64 lock includes Google Auth and
   all five new dependencies with reviewed PyPI wheel hashes. Install it after
   the normal billing requirements, never by adding it to the billing lock:

   ```sh
   python -m pip install --require-hashes --only-binary=:all: -r requirements-foundations-drive-test.lock
   python -m pip check
   ```

   Configure the credential at
   `/etc/secrets/.nija-course-drive-reader.json`. Set
   `NIJA_COURSE_DRIVE_TEST_ONLY=true`, `NIJA_COURSE_SANDBOX_MODE=true` and
   `NIJA_COURSE_DRIVE_MANIFEST` to the approved JSON array. Each entry consists of
   `id`, `title`, `sha256`, `size_bytes`, `file_id`, and `revision_id`. Pin the
   SHA-256 of those exact JSON bytes in `NIJA_COURSE_VIDEO_MANIFEST_SHA256`. Do not
   configure the S3 or local origin alongside Drive.
4. Verify the catalog from the sandbox Shell with the existing
   `verify_video_inventory(*configured_catalog())` check; require all ten versions
   and independent manifest digest agreement. Then verify entitled Safari playback
   and seeking, ordinary downloads, denied signed-out and refunded requests, and
   repeat the inventory after a sandbox restart. Do not send test events to live
   checkout or treat local fixtures as provider evidence.

The adapter checks file identity, head revision and download permission both
before and after a bounded full read (4 MiB maximum), and verifies SHA-256
before returning bytes or a range. It intentionally has no storage cache,
public redirect, URL override, or fallback to a mutable origin. This is a sandbox
diagnostic, not a scalable streaming design: measure response latency and resource
usage with all ten small files before proposing a production adapter. To roll back,
disable the Drive TEST flag and restore the prior sandbox deployment. Do not
remove any IONOS asset as part of this procedure.

Google revision and download contracts:
https://developers.google.com/workspace/drive/api/guides/manage-revisions
and https://developers.google.com/workspace/drive/api/guides/manage-downloads.
File metadata: https://developers.google.com/workspace/drive/api/reference/rest/v3/files.
Wheel integrity: https://pip.pypa.io/en/stable/topics/secure-installs/.
