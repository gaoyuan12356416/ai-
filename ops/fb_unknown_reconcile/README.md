# FB unknown publication receipt lookup

An interrupted or malformed Graph response can leave a successful publication in
`unknown` without its video ID. The ordinary reconciliation job selects
`submitted` rows, so these tasks previously had no automatic readback path.

The existing five-minute reconciliation unit now runs a bounded GET-only lookup
after its normal work. No publication owner restart or platform POST is needed.
Each cycle checks up to 20 unknown automatic-template tasks in 180 seconds;
each cycle shares capacity between due retries and uninspected tasks, so a large
historical backlog cannot starve either group. Every unsuccessful check gets a
durable next-check time. The first three checks use five-minute backoff, then thirty
minutes, and after six checks six hours. One task or credential failure does not
block the remaining tasks or the normal reconciliation job.

The lookup reads the original Page's `published_posts` edge in the original
request window, matches the exact task-specific frozen short URL, and reads the
attached video. It confirms only one matching post with the same Page, URL and
creation window, plus explicit ready/complete/published video status. Native
task, ledger and run status change in one transaction after rechecking task and
attempt identity, active leases and conflicting video ownership. Original
publication attempts remain unchanged. A missing post or denied read does not
prove publication failure and never permits replay or clears an unknown fence.
Unresolved tasks show the last check, reason and next check in their existing
error detail; original errors and safe evidence remain in additive audit tables.

Reference: [Meta Page published posts](https://developers.facebook.com/docs/graph-api/reference/page/published_posts/).

Validation:

```text
python -m unittest discover -s tests -p test_fb_unknown_receipts.py -v
python -m py_compile ops/fb_unknown_reconcile/worker.py ops/fb_unknown_reconcile/deploy.py
```

Deploy only from the exact GitHub-pushed commit checked out on the CPU server:

```text
python3 ops/fb_unknown_reconcile/deploy.py prepare --folder /mnt/data-disk/fb-unknown-reconcile-20261202/release --commit COMMIT
```

Preparation verifies the mounted data disk and makes an online SQLite backup.
Run the staged worker as `fb-auto-post` with `/etc/fb-auto-post.env`, initially
without `--apply`, using `--run-id 427 --run-id 428 --max-tasks 40 --max-seconds 600`.
Inspect positive matches, then apply that scope and enable the regular hook:

```text
python3 ops/fb_unknown_reconcile/deploy.py activate --folder /mnt/data-disk/fb-unknown-reconcile-20261202/release
```

Verify the next real timer invocation, native task/ledger receipts, preserved
publication attempts and unchanged owner PID. Rollback removes the future hook
without killing an active lookup or restoring old business data:

```text
python3 ops/fb_unknown_reconcile/deploy.py rollback --folder /mnt/data-disk/fb-unknown-reconcile-20261202/release
```

Keep the additive audit tables and all confirmed publication facts on rollback.
