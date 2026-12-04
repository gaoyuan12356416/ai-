# AI editor automatic custom-material intake

New AI render tasks enroll for delivery in the same SQLite transaction that
creates the task. After a verified render completes, the existing material
worker resolves the real, owner-scoped catalog imports and queues its output:

| Source catalog | Material API app_id | Actual material product |
| --- | --- | --- |
| DramaWave | 3214 | Drama-社媒专用素材 |
| MoboReels | 3642 | 社媒moboreel |

Local uploads require the user to select the product and original drama. Mixed
catalog sources require selecting one of the actual source versions. Source
filenames are never used as catalog identity. The authenticated session email
is frozen for the existing initiator mapping; it does not enter the creative
operation hash or public task DTO.

Both automatic and manual intake use `ai_youtube_final_material` and its
existing content signature, COS copy, receipt reconciliation and task ID
uniqueness. The old `/youtube-material/` routes remain compatible; the generic
UI uses `/material-source/`. Unknown external outcomes are reconciled without
reposting. An intake error does not change render status or prevent downloads.
The new `ai_editor_material_intake` table retains preparation state and retries.

Existing completed works are not automatically backfilled. They can be
submitted from My Works. Each newly rendered revision enrolls independently;
opening or refreshing works performs only local receipt reads.

## Verification

```
python -m unittest tests.test_ai_video_editing_material_auto tests.test_ai_video_editing_youtube_material tests.test_ai_video_editing_runtime tests.test_youtube_regular_editing tests.test_ai_video_editing_studio
node --check static/video-editing-ai-studio.js
node --check static/video-editing-ai-youtube-material.js
```

Serve `static/` on `127.0.0.1:18964`, then run the isolated browser fixture
`tests/ai_editor_auto_material_ui_qa.js` with `playwright-cli run-code --filename`.
It verifies both product labels/IDs and local-upload binding through the real UI
without a production write. Screenshot artifacts belong in `output/playwright/`.

## Deployment and rollback

From a clean checkout of the exact pushed GitHub commit on the CPU server:

```
python3 ops/editor-auto-material/deploy.py install --base <active-release-hash> --version <pushed-hash>
python3 ops/editor-auto-material/deploy.py resume --manifest <printed-manifest>
python3 ops/editor-auto-material/deploy.py rollback --manifest <printed-manifest>
```

The installer validates changed live files, backs up SQLite online, stages the
patched package over the active release, and uses the existing CPU editor safe
switch. Only `ai-video-editing.service` restarts; GPU rendering and unrelated
publishing services continue. The three changed static assets are updated in
both served directories after activation. If affected CPU work is active, the
service is left running and the staged manifest can be resumed.

Rollback restores the previous compatible code/static files. It never restores
the backup database or erases COS files, material IDs, pending intents, leases,
or unknown outcomes. Pending automatic preparation resumes on redeployment;
already-submitted delivery receipts remain readable by the prior worker.
