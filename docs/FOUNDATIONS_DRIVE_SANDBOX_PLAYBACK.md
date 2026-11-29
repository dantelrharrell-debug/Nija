# Foundations private Google Drive rehearsal

This opt-in adapter is for the existing Foundations TEST service only. It has no
effect on production, checkout, or other media origins. Neither Drive permissions
nor IONOS files should be changed from this rehearsal.

1. Keep the originals owner-only and use only a dedicated Google service identity
   with Viewer access to the approved rehearsal files. Do not reuse an owner's
   personal OAuth grant, make a public link, or grant Drive-wide access to unrelated
   files. Use an approved credential stored only as a Render Secret File, never in
   this repository, logs, or chat.
2. Using the owner identity, retain the exact verified MP4 revisions with Drive's
   Keep Forever option. The sandbox identity remains read-only and cannot pin or
   replace revisions. Independently confirm those revisions can be read by the
   sandbox identity with the Drive read-only scope.
3. After authorized dependency review, install the Google Auth SDK only in this
   sandbox. The local adapter smoke test used `google-auth==2.63.1`. The publisher's
   universal wheel SHA-256 from PyPI is
   `3c977ca57114a302c2589f3a24be7ca1b6862d30da7619f4230a78809f58a0e9`.
   Review and pin the complete resolved dependency set before hosted use.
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

The adapter performs a bounded full read (4 MiB maximum) and checks SHA-256 on each
request before returning bytes or a range. It intentionally has no storage cache,
public redirect, URL override, or fallback to a mutable origin. This is a sandbox
diagnostic, not a scalable streaming design: measure response latency and resource
usage with all ten small files before proposing a production adapter. To roll back,
disable the Drive TEST flag and restore the prior sandbox deployment. Do not
remove any IONOS asset as part of this procedure.

Google revision and download contracts:
https://developers.google.com/workspace/drive/api/guides/manage-revisions
and https://developers.google.com/workspace/drive/api/guides/manage-downloads.
