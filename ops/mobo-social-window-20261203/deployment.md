# Production deployment: 2026-12-03

CPU host: `43.166.187.96`. All times below are Beijing time (UTC+8).
GitHub source was pushed before staging and activation.

- Main implementation: `5bf78765d87ccc6e7d4119318b9b27b3c94f24ba`.
- X mixed-product fallback correction: `cefe91d90449ca7f89acb4d678f3ab7465e06e36`.
- Branch: `codex/mobo-social-launch-window-20261203` in `gaoyuan12356416/ai-`.
- Clean server checkout: `/mnt/data-disk/mobo-social-window-20261203/source`.

## Active releases

All folders below are relative to `/mnt/data-disk/mobo-social-window-20261203/`.

| Lane | Owner | Release folder | Source commit | Verified active |
| --- | --- | --- | --- | --- |
| FB | `fb-auto-post-service.service` | `release/fb` | `5bf78765` | 10:40:56 |
| X Tag | `x-tag-auto.service` | `release/x-v2` | `cefe91d9` | 10:40:42 |
| Legacy X | `x-auto-post-service.service` | `release/legacy_x` | `5bf78765` | 10:40:28 |

Each active runtime is its release folder's `candidate` subdirectory. Its
manifest records active status, installed hashes, previous pointer and unchanged
template configuration digest. The unused `release/x` directory was a failed
test stage and was never activated; do not use it for recovery.

## Validation

- 24 focused local tests passed.
- Tests against the actual composite server runtimes passed: FB 17, X Tag 17,
  legacy X 2 (36 runtime checks total).
- Read-only real catalog checks at 10:39: FB English 7-day window yielded 248
  materials across 8 stories; X Tag yielded 8 stories; legacy X yielded 11
  stories under its existing broader material-source scope. Every returned
  timestamp was inside the requested interval. A query guard confirmed no
  product-time table or schedule lookup in these selection checks.
- The FB and X Tag future 24-hour window returned zero supplied future catalog
  timestamps. This is a valid empty result, not product-schedule prediction.
- All three process working directories and installed file hashes matched the
  tested candidate. All configuration digests were unchanged.
- Scoped scheduler restore reports had `ok: true` and no restore errors;
  relevant daemons/timers/paths were running with deliberate pauses preserved.
- All three public template pages returned HTTP 200 with the social-launch-time
  help marker. No new error-level journal entries were observed after switching.
- No test post, replay, promotion creation or template enable change was used.

Runtime test logs are `tests.txt` in each release folder. FB scheduler acceptance
is `release/fb/schedulers-after.json`; X Tag is
`release/x-v2/schedulers-apply-after.json`; legacy X is
`release/legacy_x/apply-schedulers-after.json`.

## Backups and rollback

Each successful release folder contains `manifest.json`, online SQLite backup
`ledger-before.sqlite3`, prior static help text (`static-*.before`) and switch
records. Prior code pointers remain available:

- FB: `/mnt/data-disk/fb-excel-moboreels-20261203/release/candidate`
- X Tag: `/mnt/data-disk/repost-selection-fb-x-20261202/release/candidate-x`
- Legacy X: `/mnt/data-disk/social-480-20261119/release-81f9b49f86a7/x/candidate`

Run the relevant lane's recovery command on the CPU server. Rollback restores
code and help text while preserving the current ledger, receipts, credentials
and reservations. Do not restore the old SQLite backup over current business
history. The installer checks for intervening releases before restoring files.

```sh
python3 /mnt/data-disk/mobo-social-window-20261203/source/scripts/deploy_mobo_social_window.py rollback --lane fb --folder /mnt/data-disk/mobo-social-window-20261203/release/fb
python3 /mnt/data-disk/mobo-social-window-20261203/source/scripts/deploy_mobo_social_window.py rollback --lane x --folder /mnt/data-disk/mobo-social-window-20261203/release/x-v2
python3 /mnt/data-disk/mobo-social-window-20261203/source/scripts/deploy_mobo_social_window.py rollback --lane legacy_x --folder /mnt/data-disk/mobo-social-window-20261203/release/legacy_x
```

Rollback has not been executed; it intentionally reinstates the former time
behavior and is only for recovery from a release problem.
