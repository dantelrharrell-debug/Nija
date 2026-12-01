# Foundations private lesson playback (preview candidate)

No storage provider is provisioned by this change. The current course portal, checkout,
downloads and customer entitlements are unchanged without both video settings below.
Do not use public static paths, a source repository, or an ephemeral Render filesystem
for paid masters. Do not upload to billing Postgres as a substitute for streaming storage.

## Prepare the private source

Select an approved durable store with a private, read-only runtime mount. The portal
service and content must be separately deployable and the portal process must not be
able to modify the mount. Never operate the origin as a public file server. For versioned S3, use the optional object adapter below.

On a trusted staging device, match the exact owner-approved lesson inventory and record
bytes and SHA-256 for each original. Use H.264/AAC seeking-compatible MP4 as needed,
keeping originals untouched. Name verified delivery files <sha256>.mp4. Create
manifest.json, a JSON array with id, title, sha256 and size_bytes for each lesson.
Pin the manifest SHA-256 separately. Set NIJA_COURSE_VIDEO_ROOT to the canonical
absolute private mount and NIJA_COURSE_VIDEO_MANIFEST_SHA256 to the manifest hash.
The mount must not be underneath the app tree or system temporary paths. Verify in the
target host, before any release:

```sh
python -c 'from course_private_video import configured_catalog, verify_video_inventory; print("Verified videos:", verify_video_inventory(*configured_catalog()))'
```

Require every intended paid file to match and the portal worker's actual filesystem
mount to be read-only. Changing POSIX permissions alone is not sufficient. The
portal rejects writable mount descriptors for the root, manifest, or media file. The
operator inventory check cryptographically verifies file bytes; runtime rechecks
the pinned manifest, file type, size, and read-only mount flags per request. Keep
the underlying storage immutable to other writers; a read-only portal bind alone
does not prevent out-of-band replacement via a different writable mount. Do not enable the route with mutable public storage.

### Sealed snapshots on the existing TEST disk

The isolated course sandbox can test its staged recovery files on Linux using a
sealed in-memory copy of each requested lesson. The worker copies at most 48 MiB,
seals the copy against writes and size changes, and verifies SHA-256 of that exact
copy before sending any bytes. A single concurrent video response per worker
leaves capacity for checkout and other requests. Invalid or changed staged bytes
fail closed. Normal video requests still recheck buyer access.

Set `NIJA_COURSE_SEALED_VIDEO_SNAPSHOT=true` only on Render service
`srv-dbc4oe5g1s2s73925fb0` with sandbox mode, isolated billing database, and a TEST
Stripe identity already configured. Use a private
`/var/data/foundations/.recovery/video-candidate-<run-id>` directory owned by the
runtime user. The pinned manifest and digest-named MP4s must be owner-readable
only, mode 0400. Supply the two video origin settings from the verified recovery
record and leave S3 settings unset. This mode does not require a new service or
dependency. Keep the production read-only or versioned private origin requirement.

Use the same inventory command before and after restarting the TEST service. Test
signed-in downloads, seek ranges, denied requests, and revocation on the hosted
route. To disable this mode, remove the three media settings from the sandbox
together. Keep the recovered originals and the previous verified deployment.

## Acceptance and rollback

In the isolated sandbox, verify test-account entitlements and exact media inventory.
Test GET, HEAD and seeking with clean mobile Safari and desktop sessions; deny signed-out,
non-entitled, invalid and refunded access, including a new seek after revocation. Ensure
the endpoint returns a private no-store response, and check ordinary downloads, checkout
handoff and recovery remain unchanged. Confirm provider readback latency and request
capacity during simultaneous video seeks; there is no authorization cache or signed
public link to bypass live entitlement checks. Test restart and media durability.

After a separately approved rollout and positive entitled playback, retire old public
copies and verify public denial on the previous URLs. Preserve private masters, historical
payments, earlier entitlements and the existing recovery path. Rollback disables the
optional catalog by removing its two settings; do not re-expose retired media or restore
the retired ClickBank browser grant. No new live settings, billing or IONOS publish is
included in this change.

### Optional versioned S3 storage

Use an existing authorized private, versioned Amazon S3 bucket with public access
blocked. Preserve the pinned versions against deletion using Object Lock and a
separate provisioning identity. The portal needs only GetObjectVersion on the
course prefix. Upload each verified original as a single-part object with an
S3 SHA-256 checksum at `foundations/<sha256>.mp4`. A missing or composite
checksum fails verification. Use the regional S3 endpoint in the commercial
AWS partition. Keep credentials in the service secret settings.

Set NIJA_COURSE_S3_BUCKET, NIJA_COURSE_S3_REGION, NIJA_COURSE_S3_ACCESS_KEY_ID,
NIJA_COURSE_S3_SECRET_ACCESS_KEY and, for temporary credentials,
NIJA_COURSE_S3_SESSION_TOKEN. Rotate temporary credentials before expiry.
Put the existing manifest JSON with a non-null S3 version string in each
entry's additional `version` field in NIJA_COURSE_OBJECT_MANIFEST. Pin the
SHA-256 of its exact UTF-8 bytes in NIJA_COURSE_VIDEO_MANIFEST_SHA256.
Run the inventory command above from the candidate, repeat after restart, and
compare the count and ordered lesson mappings to the independent source ledger.
The adapter reads each version in full for inventory verification. Buyer
requests recheck entitlement and the stored version's full SHA-256 and size
before serving bytes. A busy video stream returns 503 with Retry-After for
another stream in the same worker. The portal never redirects buyers to S3.

To roll back, restore the prior verified deployment and media settings together.

### Sandbox checksum and restart evidence

After the exact reviewed candidate is running, use this in the Shell of the
existing isolated course sandbox only. Confirm its database connection points
to the approved sandbox database before running it. The check uses PostgreSQL
read-only transactions, skips table creation, and prints counts and the
service revision, not asset bytes or credentials. Do not run it as a public
endpoint, against production billing, or against a writable media origin.

```sh
python -B - <<'PY'
from datetime import datetime, timezone
import json
import os

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from course_portal import PortalStore
from course_private_video import configured_catalog, verify_video_inventory

if (os.getenv("RENDER_SERVICE_ID") != "srv-dbc4oe5g1s2s73925fb0"
        or os.getenv("NIJA_COURSE_SANDBOX_MODE", "").lower() != "true"):
    raise SystemExit("intended_course_sandbox_required")
engine = None
try:
    url = make_url(os.environ["BILLING_DATABASE_URL"].strip())
    if url.drivername not in {"postgresql", "postgresql+psycopg2"}:
        raise ValueError("sandbox_postgresql_required")
    engine = create_engine(url, connect_args={
        "options": "-c default_transaction_read_only=on -c statement_timeout=30000",
    })
    with engine.connect() as connection:
        if connection.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
            raise ValueError("database_read_only_required")
    bundle = PortalStore(engine, initialize=False).verify_bundle_inventory()
    root, catalog = configured_catalog()
    if bundle["package_assets_verified"] != 8 or len(catalog) != 10:
        raise ValueError("course_inventory_incomplete")
    videos = verify_video_inventory(root, catalog)
    if videos != 10:
        raise ValueError("course_inventory_incomplete")
    print(json.dumps({
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "render_commit": os.getenv("RENDER_GIT_COMMIT"),
        "render_instance": os.getenv("RENDER_INSTANCE_ID"),
        "video_manifest_sha256": os.getenv("NIJA_COURSE_VIDEO_MANIFEST_SHA256"),
        "video_assets_verified": videos,
        **bundle,
    }))
except Exception:
    raise SystemExit("course_inventory_not_verified") from None
finally:
    if engine is not None:
        engine.dispose()
PY
```

Compare both digests to the separately reviewed private manifests, not just the
18/18 count. Repeat in a new process after an approved sandbox restart, retaining
the before/after observations and deployment evidence. A ready response or an
attached disk alone does not verify asset hashes or persistence.
