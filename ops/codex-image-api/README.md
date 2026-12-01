# Asynchronous Codex image API

Three authenticated public endpoints under /api/image-generation/tasks. Each input URL
is one independent image; groups share prompts, while the batch shares one task ID.
Each `image_urls` entry may be an object with `image_url` and a non-empty `title`.
The queue freezes that image's title together with its group's prompt as the actual
generation request. Legacy URL strings keep their original prompt and canonical
idempotency hash. Titles participate in new-request hashes, so changing a title
requires a new `request_id`. No historical task rewrite is needed.
`image_id` is optional for each titled reference object. The caller supplies a
non-blank string (recommended for IDs with leading zeros or long numbers) or an
integer. Any ID is stored with the image and returned unchanged, with the same
JSON type, in its terminal result whether successful or failed. Results for omitted
IDs have `image_id: null`. The ID is correlation data, independent of generation,
and participates in the request hash only when supplied. Result ordering is unchanged.
`task_id` is always 35 ASCII characters: `ig_` plus `uuid.uuid4().hex` (32 lowercase
hexadecimal characters), matching `^ig_[0-9a-f]{32}$`.
The API only writes/reads SQLite. A singleton worker orchestrates downloads,
unprivileged Codex subprocess units, image validation and verified COS uploads.

## Client documentation

Run `python build_docs.py OUTPUT_DIRECTORY` to produce a standalone Chinese HTML
guide and OpenAPI 3.0 JSON. Documents contain placeholders, never credentials.
HTTP access requires the existing screenshot API Token and an allowlisted source
IP (101.32.30.18 or 206.54.43.29). Token rotation is read directly from the
existing backend environment file.

## Deployment

Commit and push to gaoyuan12356416/ai- first. Fetch the exact commit into the private
bare mirror under /mnt/data-disk/codex-image-api/source.git; export only
ops/codex-image-api into /opt/codex-image-api/releases/COMMIT. Verify the commit,
run `python3 -m unittest test_image_api.py`, then run `python3 install.py COMMIT`
from that release. The installer verifies the mounted data disk, saves affected
configuration and an online SQLite snapshot, installs the dedicated low-privilege
runner account, switches the release, starts only the two new services, and
validates/reloads Nginx. Other application and publishing services are unchanged.

The host relocates /opt to the data disk. Each child namespace therefore mounts
the resolved immutable code directory read-only, and only its image work directory
read-write. The rest of /mnt and /root are unavailable. Transient-unit UMask=0022
is required for systemd 239 namespace traversal; all task directories are created
0700 and runner.py sets umask 0077 before writes. The runner receives only a private
Codex login copy; COS and API credentials remain in the privileged orchestrator.
Codex runs with approvals bypassed only inside this external OS isolation.

## State and recovery

SQLite: /mnt/data-disk/codex-image-api/state.sqlite3. Generated files, receipts and
upload checkpoints: jobs/TASK/ORDINAL. Code rollback never restores an old ledger.
The worker has one filesystem lock and transactionally claims one image at a time.
A schema update adds the nullable `images.image_id_json` column on API startup;
existing rows and omission-based idempotency keys stay unchanged. The previous
worker can read and finish rows in the updated database and need not restart for
this API-only change. A code rollback preserves the column and existing IDs.
A generation attempt is committed before its unit is launched. On restart, the
worker inspects that unit rather than spawning again. Each child runs outside the
worker service cgroup and survives a worker restart. A dead process without a
receipt is a visible failure; completed local images resume only the upload step.
Ordinary generation failures get up to three more attempts on the primary model
after 2, 4 and 8 seconds. A model HTTP 429 switches that image straight to
`IMAGE_API_FALLBACK_MODEL` (default `gpt-6-sol`) for one final attempt. Each
invocation uses the same checked reference, and a verified generated file ends
retries immediately. Per-invocation logs and the final model/outcome sequence
are kept in the original image unit's work directory.
COS keys are deterministic. HEAD checksum/size verification reconciles an unknown
PUT result before considering another upload. Successful outputs are not remade during recovery.

## Explicit manual retries (v1.3, 2026-12-01)

`POST /api/image-generation/tasks/retry` accepts the original `task_id`, a required
1–200 character `request_id`, and the existing `items[].prompt/image_urls[]` object
format. Send complete new URL/title/prompt values. Both succeeded and failed images
can be regenerated; locate each original image by its type-preserved `image_id`.
Duplicate/missing IDs require the original `item_index` and `image_index` inside the
image object. Both locators, if present, must agree. IDs, total and ordering stay fixed.

An accepted image gets a new generation number and returns to queued; task `done`
becomes false, results remain null until the whole batch finishes, and counts reflect
each image's latest round. Other images retain their state. Busy images and invalid
members are listed in `skipped` without blocking valid members. First acceptance is
202; replay of the same accepted request is 200 and never resets again; changed
content under the same retry key is 409. Zero acceptance is 409 with skipped reasons,
without consuming the key. A new retry after partial acceptance needs a new key.

The additive `images.generation` defaults to zero. Existing artifact locations and
claims remain valid. Subsequent directories and COS keys include `round-NNNNNN`;
explicit retry therefore never reuses the old generated checkpoint or overwrites an
old public object. `retry_requested` events snapshot previous inputs, results and
attempts atomically with the request receipt and resets. Worker updates require the
same attempt and generation. Retries join the queue by their new enqueue timestamp.
Normal GETs, restarts and idempotent request replays do not regenerate successful
outputs; an explicit new retry does. Existing automatic model retries are unchanged.

Deploy this upgrade using `python3 release_retry.py deploy` from the immutable,
GitHub-fetched release, rather than the initial installer's simultaneous restart.
The helper takes an online database and code backup, pins and gracefully replaces
only the worker first, then exposes the new API. It does not rewrite Nginx, env or
base units, signal model units, or wait for unrelated jobs. The temporary worker
override is removed after activation. An unfinished switch retains its manifest.

The emitted rollback command is `python3 /ABSOLUTE/NEW/RELEASE/ops/codex-image-api/
release_retry.py rollback /ABSOLUTE/BACKUP/manifest.json` (one shell line). It first
withdraws the new API while pinning the compatible worker. If generation>0 images
are queued/running it reports `rollback_draining_retries`; rerun the same command
after those retries finish to revert the worker. Other original jobs continue.
Never use the old generic rollback while new rounds are pending. All rollbacks
retain the current database, snapshots, credentials and public image objects.

Inspect `systemctl status codex-image-api codex-image-worker`, loopback GET
http://127.0.0.1:18853/health, and private per-attempt logs. Never publish raw Codex
logs or authentication files. Local health is not a public API endpoint.

## Validation

`python3 canary.py submit LABEL` deliberately creates a real generation batch and
uploads a harmless reference fixture. `python3 canary.py status LABEL` reads its
status. Submission is idempotent per label; keep previous failed acceptance records.
It includes two different image prompts and one intentionally missing reference.
Do not schedule this command or rerun with new labels without a verification need.
The production allowlist can be tested from a disallowed source, including spoofed
forwarding headers. Document successful calls separately for each allowlisted
source IP tested. Loopback tests cover the backend service.

## Rollback

Run `python3 /opt/codex-image-api/current/ops/codex-image-api/rollback.py MANIFEST`
with the exact manifest.json path printed by the installer. It restores only this
feature's code/config, preserves SQLite/receipts/COS data, validates Nginx and reloads.
Rolling back to a previous release preserves active per-image units. Withdrawing
the initial installation waits for this service's in-flight images only, then
disables the two services and removes only the new route/config. Queued records
remain available for a later reinstall. The low-privilege user and data stay intact.
